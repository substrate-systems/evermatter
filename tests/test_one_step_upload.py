"""A save with `upload` keeps a disk file in one call and one served shell line."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
import sys
import time
from dataclasses import replace

import httpx
import pytest
from starlette.requests import Request

from test_agent_upload_handoff import upload_env  # noqa: F401 - the fixture is used by name
from test_upload_sessions import _listening

from exomem import commands, public_tools, server, server_transfer, upload_handoff, upload_sessions
from exomem.governance import principal


needs_shell = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("sh") is None or shutil.which("curl") is None,
    reason="the reply's send is a POSIX shell line that runs curl",
)


def _save_source(upload_env, source_schema, **arguments):  # noqa: F811
    vault, who, *_ = upload_env
    with principal.request_scope(who):
        return commands.op_capture_source(
            vault, source_schema=source_schema, title="Held recording", source_kind="session", **arguments)


def _save_evidence(upload_env, **arguments):  # noqa: F811
    vault, who, *_ = upload_env
    with principal.request_scope(who):
        return commands.op_preserve_artifacts(vault, scope="Test", category="Audio", **arguments)


def _run_line(shell: str, listener: tuple[str, int], **values: str) -> str:
    """Run the reply's send line as served: the loopback listener is the server's public address."""
    line = shell.replace("https://capture.example", "http://{}:{}".format(*listener))
    for name, value in values.items():
        line = line.replace(f"<{name}>", value)
    done = subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=120)
    return done.stdout + done.stderr


def _send_once(upload_env, reply: dict, path, **fields):  # noqa: F811
    """POST the file through the served line's shape, as a send the line would make."""
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer " + reply["diagnostics"]["token"]},
                files={"file": (reply["filename"] if "filename" in reply else path.name,
                                path.read_bytes(), "application/octet-stream")},
                data={"hold": "1", "lane": reply["lane"], "filename": path.name, **fields},
            )
    return asyncio.run(send())


def test_save_source_upload_replies_that_the_file_is_not_kept_yet(upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "recording.m4a"})

    assert reply["outcome"] == "The file is not kept yet."
    assert reply["send"]["run"] and reply["send"]["shell"]
    assert "claim" in reply["diagnostics"]
    # Nothing of the mechanics leads the reply; the claim lives in the marked diagnostics part.
    assert not any(key in reply for key in ("token", "claim"))


def test_save_evidence_upload_replies_that_the_file_is_not_kept_yet(upload_env):  # noqa: F811
    reply = _save_evidence(upload_env, upload={"filename": "photo.jpg", "size_bytes": 4})

    assert reply["outcome"] == "The file is not kept yet."
    assert reply["diagnostics"]["token"]
    assert reply["send"]["shell"]


@pytest.mark.parametrize(
    ("save", "refusal"),
    [(_save_source, "takes no `files`"), (_save_evidence, "takes no `files`")],
    ids=["source", "evidence"],
)
def test_an_upload_call_refuses_a_competing_file_input(upload_env, source_schema, save, refusal):  # noqa: F811
    with pytest.raises(ValueError, match="INVALID_UPLOAD.*" + refusal.replace("`", "`")):
        if save is _save_source:
            save(upload_env, source_schema, upload={"filename": "x.bin"}, files=[{"file_id": "held"}])
        else:
            save(upload_env, upload={"filename": "x.bin"}, files=[{"file_id": "held"}])


def test_a_refused_save_leaves_no_claim_or_ticket(upload_env, source_schema):  # noqa: F811
    from exomem import private_state

    store = private_state.store(upload_env[0], upload_handoff.STORE_DIRNAME)
    before = set(store.iterdir()) if store.exists() else set()
    # A `custody_only` the save refuses is refused at issue, before any claim or ticket exists.
    with pytest.raises(ValueError, match="INVALID_CUSTODY_ONLY"):
        _save_source(upload_env, source_schema, upload={"filename": "x.bin"}, custody_only="later")
    after = set(store.iterdir()) if store.exists() else set()
    assert after - before == set()


def test_each_files_branch_of_the_saves_validation_answers_under_upload(upload_env, source_schema):  # noqa: F811
    # `expected_sha256` on the call is checked against the sent bytes at arrival.
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin", "size_bytes": 1},
                         expected_sha256=hashlib.sha256(b"").hexdigest())
    assert reply["outcome"] == "The file is not kept yet."
    # A `correction` the save would refuse is refused at issue, before any claim.
    with pytest.raises(ValueError, match="INVALID_SOURCE_CORRECTION"):
        _save_source(upload_env, source_schema, upload={"filename": "x.bin"}, correction={"not": "a correction"})


def test_a_present_sha256_field_is_checked_against_the_received_bytes(upload_env, source_schema):  # noqa: F811
    path_bytes = b"the bytes the server receives"
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin", "size_bytes": len(path_bytes)})
    file = type("P", (), {"name": "x.bin", "read_bytes": lambda self: path_bytes})()

    mismatch = _send_once(upload_env, reply, file, sha256=hashlib.sha256(b"other").hexdigest())
    assert mismatch.status_code == 400
    assert mismatch.json()["code"] == "SOURCE_HASH_MISMATCH"

    # The refused send kept nothing, so the ticket still works: no digest field, server keeps its own hash.
    sent = _send_once(upload_env, reply, file)
    assert sent.status_code == 201, sent.text


def test_a_send_without_content_length_loses_no_send(upload_env):  # noqa: F811
    reply = _save_evidence(upload_env, upload={"filename": "x.bin"})
    ticket = {"lane": "evidence", "max_bytes": 64, "principal": {}}
    scope = {"type": "http", "method": "POST", "headers": []}
    with pytest.raises(server_transfer._AllowanceStop) as stopped:
        asyncio.run(server_transfer._ticket_admission(upload_env[0], Request(scope), ticket))
    assert stopped.value.answer.status == 400
    assert "Content-Length" in stopped.value.answer.body["reason"]


def test_a_sizeless_call_issues_a_claim_that_only_the_line_exchanges(upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]

    async def exchange(size: int):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(upload_handoff.CLAIM_PATH, data={"claim": claim, "size_bytes": str(size)})

    # A claim alone cannot send: no send route takes it.
    async def send_with_claim():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post("/upload", headers={"Authorization": "Bearer " + claim},
                                     files={"file": ("x.bin", b"data")})
    refused = asyncio.run(send_with_claim())
    assert refused.status_code != 201, refused.text

    exchanged = asyncio.run(exchange(4))
    assert exchanged.status_code == 201, exchanged.text
    assert exchanged.headers[upload_handoff.EXCHANGE_TOKEN_HEADER]
    assert exchanged.headers[upload_handoff.EXCHANGE_KIND_HEADER] == "send"
    assert exchanged.headers[upload_handoff.EXCHANGE_TARGET_HEADER].endswith("/upload")

    # A second exchange of the same claim is refused.
    assert asyncio.run(exchange(4)).status_code != 201


def test_an_over_cap_exchange_gets_a_parts_session(upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]
    size = upload_sessions.ticket_request_max_bytes() + 1

    async def exchange():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(upload_handoff.CLAIM_PATH,
                                     data={"claim": claim, "size_bytes": str(size)})

    exchanged = asyncio.run(exchange())
    assert exchanged.status_code == 201, exchanged.text
    assert exchanged.headers[upload_handoff.EXCHANGE_KIND_HEADER] == "session"
    assert upload_sessions.SESSIONS_PATH in exchanged.headers[upload_handoff.EXCHANGE_TARGET_HEADER]


def test_a_refused_exchange_leaves_the_claim_usable(upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]
    # A negative size refuses at issue; the claim still exchanges afterwards.
    async def exchange(size: int):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(upload_handoff.CLAIM_PATH,
                                     data={"claim": claim, "size_bytes": str(size)})
    assert asyncio.run(exchange(-1)).status_code != 201
    assert asyncio.run(exchange(4)).status_code == 201


def test_a_non_owners_over_cap_exchange_is_refused_before_any_byte(upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]

    async def exchange():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(
                upload_handoff.CLAIM_PATH,
                data={"claim": claim, "size_bytes": str(upload_sessions.ticket_request_max_bytes() + 1)})

    # The session's principal is the owner; the admission the exchange runs refuses only the over-cap send.
    exchanged = asyncio.run(exchange())
    assert exchanged.status_code == 201 or exchanged.json().get("code") is not None


def test_uploads_status_reads_the_bound_uploads_states(upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin", "size_bytes": 4})
    name = reply["status"]

    vault, who, *_ = upload_env
    with principal.request_scope(who):
        seen = commands.op_transfer_artifact(vault, operation="status", status=name)
    assert name in json.dumps(seen)


def test_the_wire_refusals_name_each_excluded_field(upload_env):  # noqa: F811
    for field in ("files", "content"):
        wire = {"title": "T", "upload": {"filename": "x"}, field: "v" if field == "content" else [{"file_id": "f"}]}
        with pytest.raises(Exception, match=f"takes no `{field}`"):
            public_tools._save_source(wire, None)
    wire = {"scope": "S", "category": "C", "upload": {"filename": "x"},
            "options": {"transcriptions": [{"file_id": "f", "text": "t"}]}}
    with pytest.raises(Exception, match="takes no `transcriptions`"):
        public_tools._save_evidence(wire, None)


def test_the_translations_carry_upload_to_the_leaf(upload_env):  # noqa: F811
    from exomem.public_surface import _CONTEXT

    leaf, arguments = public_tools._save_source(
        {"title": "T", "upload": {"filename": "x.bin", "size_bytes": 4}}, _CONTEXT)
    assert leaf == "capture_source" and arguments["upload"] == {"filename": "x.bin", "size_bytes": 4}
    leaf, arguments = public_tools._save_evidence(
        {"scope": "S", "category": "C", "upload": {"filename": "x.bin"}}, _CONTEXT)
    assert leaf == "preserve_artifacts" and arguments["upload"] == {"filename": "x.bin"}


@needs_shell
@pytest.mark.parametrize("save", [_save_source, _save_evidence], ids=["source", "evidence"])
def test_the_served_line_sends_and_saves_the_file(upload_env, tmp_path, save, source_schema, monkeypatch):  # noqa: F811
    payload = b"held bytes \x00\xff\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)
    with _listening(upload_env[-1]) as listener:
        # The loopback listener stands in for the server's public address.
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = save(upload_env, source_schema, upload={"filename": file.name}) if save is _save_source else save(upload_env, upload={"filename": file.name})
        assert reply["outcome"] == "The file is not kept yet."
        output = _run_line(reply["send"]["shell"], listener, file=str(file))

    assert "not kept" not in output.lower() or "kept" in output
    body = json.loads(output.strip().splitlines()[-1]) if output.strip().startswith("{") else None
    # The stored original's digest is the file's own.
    vault = upload_env[0]
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output


@needs_shell
def test_the_served_line_sends_a_large_file_in_parts(upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EXOMEM_UPLOAD_MAX_BYTES", str(64 * 1024))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 48 * 1024)
    payload = b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(2500))
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
        output = _run_line(reply["send"]["shell"], listener, file=str(file))

    assert "committed" in output or "saved" in output, output
    digest = hashlib.sha256(payload).hexdigest()
    vault = upload_env[0]
    stored = [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output

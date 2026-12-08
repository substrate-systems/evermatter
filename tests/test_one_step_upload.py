"""A save with `upload` keeps a disk file in one call and one served shell line."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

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


def _run_line(shell: str, listener: tuple[str, int], **values: str) -> tuple[int, str]:
    """Run the reply's send line as served: the loopback listener is the server's public address.

    Returns the exit status with the output: an agent reruns a line that exits non-zero.
    """
    line = shell.replace("https://capture.example", "http://{}:{}".format(*listener))
    for name, value in values.items():
        line = line.replace(f"<{name}>", value)
    done = subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=120)
    return done.returncode, done.stdout + done.stderr


def _send_once(upload_env, reply: dict, path, **fields):  # noqa: F811
    """POST the file through the served line's shape, as a send the line would make."""
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer " + reply["diagnostics"]["token"]},
                files={"file": (reply["diagnostics"].get("filename") or path.name,
                                path.read_bytes(), "application/octet-stream")},
                data={"hold": "1", "lane": reply["diagnostics"]["lane"], "filename": path.name, **fields},
            )
    return asyncio.run(send())


def test_preserve_with_neither_files_nor_upload_is_refused(upload_env):  # noqa: F811
    with pytest.raises(ValueError, match="INVALID_PRESERVE: name `files` or `upload`"):
        commands.op_preserve_artifacts(upload_env[0], scope="Test", category="Audio")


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
    # `link` describes the declared file: it would be refused had `files` not stood in.
    reply = _save_source(
        upload_env, source_schema, upload={"filename": "clip.mp4"},
        link={"provider": "site", "provider_id": "v1", "url": "https://example.com/v/1"})
    assert reply["outcome"] == "The file is not kept yet."
    # A correction under `upload` plans against the predecessor with the declared file as its new
    # original — it is not the metadata-only branch, which keeps the stored original.
    from exomem import vault as vault_module

    vault, who, *_ = upload_env
    with principal.request_scope(who):
        earlier = commands.op_capture_source(
            vault, source_schema=source_schema, title="Earlier", source_kind="session",
            content="the earlier text")
    old_hash = vault_module.content_hash((vault / earlier["source"]["path"]).read_text())
    reply = _save_source(
        upload_env, source_schema, upload={"filename": "new.bin"},
        correction={"supersedes": earlier["source"]["ref"], "expected_hash": old_hash,
                    "reason": "Replace the text with the file."})
    assert reply["outcome"] == "The file is not kept yet."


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
    assert exchanged.headers[upload_handoff.EXCHANGE_KIND_HEADER] == "upload"
    assert exchanged.headers[upload_handoff.EXCHANGE_TARGET_HEADER] == "/upload"

    # The claim spends once: a second exchange of the same claim is refused.
    retried = asyncio.run(exchange(4))
    assert retried.status_code != 201
    assert upload_handoff.EXCHANGE_TOKEN_HEADER not in retried.headers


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
    assert exchanged.headers[upload_handoff.EXCHANGE_KIND_HEADER] == "upload-resumable"
    assert exchanged.headers[upload_handoff.EXCHANGE_TARGET_HEADER] == upload_sessions.SESSIONS_PATH


def test_a_refused_exchange_leaves_the_claim_usable(upload_env, source_schema):  # noqa: F811
    # A size `exchange_claim` itself refuses — over one request's cap for a login that cannot open a
    # session — restores the claim, so the same claim exchanges afterwards.
    vault, who, *_ = upload_env
    with principal.request_scope(replace(who, remote_owner=False)):
        reply = commands.op_capture_source(
            vault, source_schema=source_schema, title="Held recording", source_kind="session",
            upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]

    async def exchange(size: int):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(upload_handoff.CLAIM_PATH,
                                     data={"claim": claim, "size_bytes": str(size)})
    refused = asyncio.run(exchange(upload_sessions.ticket_request_max_bytes() + 1))
    assert refused.status_code != 201, refused.text
    assert asyncio.run(exchange(4)).status_code == 201


def test_a_size_the_claim_never_saw_is_refused_and_the_claim_is_untouched(
        upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]

    async def exchange(size: str):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(upload_handoff.CLAIM_PATH,
                                     data={"claim": claim, "size_bytes": size})
    refused = asyncio.run(exchange("-1"))
    assert refused.status_code != 201, refused.text
    assert refused.json()["outcome"] == (
        "Not sent: the file size could not be read. Nothing was kept; the claim still works.")
    assert asyncio.run(exchange("4")).status_code == 201


def test_two_concurrent_exchanges_of_one_claim_yield_exactly_one_ticket(
        upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]
    barrier = threading.Barrier(2)

    def exchange():
        barrier.wait(timeout=30)
        try:
            return upload_handoff.exchange_claim(upload_env[0], claim, size_bytes=4)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        minted = list(pool.map(lambda _: exchange(), range(2)))

    # The claim spends under the ticket store's lock, so only one exchange mints.
    tickets = [issued for issued in minted if issued is not None]
    assert len(tickets) == 1, minted
    assert tickets[0]["token"] and tickets[0]["kind"] == "upload"
    assert tickets[0]["target"] == "/upload"


def test_the_exchange_runs_the_evidence_allowance(upload_env, monkeypatch):  # noqa: F811
    from exomem import media_allowance, media_store

    reply = _save_evidence(upload_env, upload={"filename": "clip.mp4"})
    claim = reply["diagnostics"]["claim"]
    calls = []
    original = media_store.upload_refusal
    monkeypatch.setattr(media_store, "upload_refusal",
                        lambda *args, **kwargs: calls.append(args) or "the allowance is full")

    async def exchange():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(upload_handoff.CLAIM_PATH,
                                     data={"claim": claim, "size_bytes": "4"})

    refused = asyncio.run(exchange())
    assert refused.status_code != 201, refused.text
    assert refused.json()["code"] == media_allowance.MEDIA_ALLOWANCE_EXCEEDED
    assert refused.json()["outcome"] == (
        "Not sent: the allowance is full. Nothing was kept; the claim still works."), refused.text
    assert upload_handoff.EXCHANGE_TOKEN_HEADER not in refused.headers
    # The allowance check ran on the exchange's lane with the measured size, before any byte moved.
    assert calls and calls[0][1] == 4 and calls[0][3] == "evidence"

    # A refused issue restores the claim: the same claim still exchanges once admitted.
    monkeypatch.setattr(media_store, "upload_refusal", original)
    assert asyncio.run(exchange()).status_code == 201


def test_a_non_owners_over_cap_exchange_is_refused_before_any_byte(upload_env, source_schema):  # noqa: F811
    vault, who, *_ = upload_env
    with principal.request_scope(replace(who, remote_owner=False)):
        reply = commands.op_capture_source(
            vault, source_schema=source_schema, title="Held recording", source_kind="session",
            upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]

    async def exchange():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(
                upload_handoff.CLAIM_PATH,
                data={"claim": claim, "size_bytes": str(upload_sessions.ticket_request_max_bytes() + 1)})

    exchanged = asyncio.run(exchange())
    assert exchanged.status_code != 201
    assert upload_handoff.EXCHANGE_TOKEN_HEADER not in exchanged.headers
    assert exchanged.json()["outcome"].startswith("Not sent:")


def test_uploads_status_reads_the_bound_uploads_states(upload_env, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin", "size_bytes": 4})
    name = reply["diagnostics"]["status"]

    def state():
        vault, who, *_ = upload_env
        with principal.request_scope(who):
            return commands.op_transfer_artifact(vault, operation="status", status=name)

    assert "not_received" in json.dumps(state())

    # A send that spends the ticket writes `arriving` under the same status name.
    asyncio.run(upload_handoff.claim_upload(upload_env[0], reply["diagnostics"]["token"]))
    assert "arriving" in json.dumps(state())


def test_a_claims_status_name_reports_the_sends_outcome_after_the_exchange(
        upload_env, tmp_path, source_schema):  # noqa: F811
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    name = reply["diagnostics"]["status"]

    # The minted ticket keeps the claim's status name, so the send's outcome lands under it.
    issued = upload_handoff.exchange_claim(upload_env[0], reply["diagnostics"]["claim"], size_bytes=4)
    assert issued["status"] == name

    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    minted = {**reply, "diagnostics": {**reply["diagnostics"], "token": issued["token"]}}
    sent = _send_once(upload_env, minted, file)
    assert sent.status_code == 201, sent.text

    vault, who, *_ = upload_env
    with principal.request_scope(who):
        state = commands.op_transfer_artifact(vault, operation="status", status=name)
    assert "saved" in json.dumps(state)


def test_a_claims_status_name_reports_a_refused_send_after_the_exchange(
        upload_env, tmp_path, source_schema, monkeypatch):  # noqa: F811
    # MAX_SENDS=1: the first refusal restores the ticket, the second settles refused.
    monkeypatch.setattr(upload_handoff, "MAX_SENDS", 2)
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    name = reply["diagnostics"]["status"]
    issued = upload_handoff.exchange_claim(upload_env[0], reply["diagnostics"]["claim"], size_bytes=4)

    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    minted = {**reply, "diagnostics": {**reply["diagnostics"], "token": issued["token"]}}
    bad = hashlib.sha256(b"other").hexdigest()
    for _ in range(2):
        refused = _send_once(upload_env, minted, file, sha256=bad)
        assert refused.status_code == 400, refused.text

    vault, who, *_ = upload_env
    with principal.request_scope(who):
        state = commands.op_transfer_artifact(vault, operation="status", status=name)
    assert "refused" in json.dumps(state)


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
@pytest.mark.parametrize(
    ("save", "sentence"),
    # The Source's outcome names it by the save's title, the Evidence save by the file's name.
    [(_save_source, "Saved Held recording."), (_save_evidence, "Saved recording.bin.")],
    ids=["source", "evidence"],
)
def test_the_served_line_sends_and_saves_the_file(upload_env, tmp_path, save, sentence, source_schema, monkeypatch):  # noqa: F811
    payload = b"held bytes \x00\xff\n"
    file = tmp_path / "recording.bin"
    file.write_bytes(payload)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "scratch"))
    with _listening(upload_env[-1]) as listener:
        # The loopback listener stands in for the server's public address.
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = save(upload_env, source_schema, upload={"filename": file.name}) if save is _save_source else save(upload_env, upload={"filename": file.name})
        assert reply["outcome"] == "The file is not kept yet."
        rc, output = _run_line(reply["send"]["shell"], listener, file=str(file))
        # A committed save also removes the line's private state folder.
        folder_left = (tmp_path / "scratch" / f"exomem-upload-{reply['diagnostics']['status']}").exists()
        # A rerun after the save landed must not tell the person nothing was kept.
        rerun_rc, rerun = _run_line(reply["send"]["shell"], listener, file=str(file))

    assert rc == 0, output
    assert rerun_rc != 0 and rerun.startswith("This upload was already used"), rerun
    assert "Nothing was kept" not in rerun, rerun
    # The reply's body leads with the one plain sentence the agent repeats to the person.
    first = output.splitlines()[0]
    assert first.startswith('{') and f'"outcome":"{sentence}"' in first, output
    assert not folder_left
    # The stored original's digest is the file's own.
    vault = upload_env[0]
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output


@needs_shell
@pytest.mark.parametrize("name", ["it's recording.bin", "a;b recording.bin"])
def test_the_served_line_takes_a_path_needing_shell_quotes(
        upload_env, tmp_path, monkeypatch, source_schema, name):  # noqa: F811
    payload = b"quoted path bytes\n"
    file = tmp_path / name
    file.write_bytes(payload)
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": len(payload)})
        # The run instruction's quoting: inside the line's single quotes, a quote in the path goes as '\''.
        rc, output = _run_line(reply["send"]["shell"], listener, file=str(file).replace("'", "'\\''"))

    assert rc == 0, output
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in upload_env[0].rglob("*")
              if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output


@needs_shell
def test_the_served_line_sends_a_large_file_in_parts(upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(64 * 1024))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 48 * 1024)
    payload = b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(2500))
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
        rc, output = _run_line(reply["send"]["shell"], listener, file=str(file))

    assert rc == 0, output
    assert "committed" in output or "saved" in output, output
    digest = hashlib.sha256(payload).hexdigest()
    vault = upload_env[0]
    stored = [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output


def _no_split_prefixes() -> list[list[str]]:
    """The shells a served line must survive: bash with an empty IFS splits no unquoted expansion,
    which is how zsh always runs; zsh itself joins the run where it is installed."""
    prefixes = [["bash", "-c"]]
    if shutil.which("zsh") is not None:
        prefixes.append(["zsh", "-c"])
    return prefixes


@needs_shell
def test_the_served_line_sends_under_a_shell_that_does_not_split_fields(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    payload = b"data"
    file = tmp_path / "x.bin"
    file.write_bytes(payload)
    prefixes = _no_split_prefixes()
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        for prefix in prefixes:
            reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
            line = reply["send"]["shell"].replace("<file>", str(file))
            script = ("IFS=; " if prefix[0] == "bash" else "") + line
            done = subprocess.run([*prefix, script], capture_output=True, text=True, timeout=60)
            output = done.stdout + done.stderr
            assert done.returncode == 0, (prefix[0], output)
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in upload_env[0].rglob("*") if p.is_file()
              and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert len(stored) == len(prefixes)


@needs_shell
def test_the_parts_send_runs_under_a_shell_that_does_not_split_fields(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(64 * 1024))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 48 * 1024)
    payload = b"x" * (80 * 1024)
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    prefixes = _no_split_prefixes()
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        for prefix in prefixes:
            reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
            assert reply["diagnostics"]["claim"], reply
            line = reply["send"]["shell"].replace("<file>", str(file))
            script = ("IFS=; " if prefix[0] == "bash" else "") + line
            done = subprocess.run([*prefix, script], capture_output=True, text=True, timeout=120)
            output = done.stdout + done.stderr
            assert done.returncode == 0, (prefix[0], output)
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in upload_env[0].rglob("*") if p.is_file()
              and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert len(stored) == len(prefixes)


@needs_shell
def test_a_file_of_the_wrong_size_is_refused_before_any_byte_moves(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """The save declared 4 bytes; a 5-byte file can never satisfy it, so nothing moves or spends."""
    file = tmp_path / "x.bin"
    file.write_bytes(b"five!")
    scratch = tmp_path / "scratch"
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": 4})
        env = {**os.environ, "TMPDIR": str(scratch)}
        line = reply["send"]["shell"].replace("<file>", str(file))
        done = subprocess.run(["sh", "-c", line], env=env,
                              capture_output=True, text=True, timeout=60)
        file.write_bytes(b"data")
        kept = subprocess.run(["sh", "-c", line], env=env,
                              capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[:2] == [
        "Not sent: the file is not the size this save expected. Nothing was kept.",
        "diagnostics: call the save again without size_bytes, or with the file's exact size",
    ], output
    # The refusal is terminal for that file, so the state folder is gone; the unspent ticket saves
    # a file of the size the save declared.
    assert not list(scratch.glob("exomem-upload-*")), output
    assert kept.returncode == 0, kept.stdout + kept.stderr


@needs_shell
def test_a_parts_send_without_a_digest_tool_says_so(upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """No sha256sum or shasum: the parts send names the gap instead of 'could not be opened'."""
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(64 * 1024))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 48 * 1024)
    tools = tmp_path / "bin"
    tools.mkdir()
    for tool in ("sha256sum", "shasum"):
        stub = tools / tool
        stub.write_text("#!/bin/sh\nexit 127\n")
        stub.chmod(0o755)
    file = tmp_path / "large.bin"
    file.write_bytes(b"x" * (80 * 1024))
    scratch = tmp_path / "scratch"
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
        env = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"],
               "TMPDIR": str(scratch)}
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              env=env, capture_output=True, text=True, timeout=120)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[0] == (
        "Not sent: this sandbox has no sha256sum or shasum, which a large file needs. "
        "Nothing was kept."), output
    # Nothing was spent, so the state folder stays for a rerun with the tools installed.
    assert list(scratch.glob("exomem-upload-*")), output


def test_a_malformed_upload_declaration_names_the_field_it_needs(upload_env, source_schema):  # noqa: F811
    with pytest.raises(ValueError, match="filename"):
        _save_source(upload_env, source_schema, upload={"size_bytes": 4})
    with pytest.raises(ValueError, match="filename"):
        _save_source(upload_env, source_schema, upload={"filename": " folder/x.bin "})


@needs_shell
def test_a_refused_save_on_arrival_leaves_the_held_file_redeemable(
        upload_env, tmp_path, source_schema, monkeypatch):  # noqa: F811
    """A capture leaf's OpError reaches the line as 'Not saved', and the hold stays redeemable."""
    from exomem import client_artifacts
    from exomem.cli_ops import OpError

    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})

        def refused(*_args, **_kwargs):
            # A refusal that wrote a held candidate leaves the intake keeping nothing.
            raise OpError("SOURCE_STORE_REFUSED", "the leaf refused this file",
                          details={"held": {"held_id": "candidate-1"}})

        original = client_artifacts.capture_source_artifacts
        monkeypatch.setattr(client_artifacts, "capture_source_artifacts", refused)
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              capture_output=True, text=True, timeout=60)
    monkeypatch.setattr(client_artifacts, "capture_source_artifacts", original)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    body = json.loads(output.splitlines()[0])
    assert body["outcome"].startswith("Not saved:"), output
    assert "the leaf refused this file" in body["outcome"], output
    handle = body["diagnostics"]["file"]

    # The refusal kept nothing of the save, so the held handle redeems through the same call.
    redeemed = _save_source(upload_env, source_schema, files=[handle])
    assert redeemed["files"][0]["outcome"] == "stored", redeemed
    assert redeemed["files"][0]["hash"] == hashlib.sha256(b"data").hexdigest()


def _send_ticket(upload_env, ticket, path):  # noqa: F811
    """POST the file against a bare `upload_files` ticket (its token sits at the top level)."""
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(
                "/upload", headers={"Authorization": "Bearer " + ticket["token"]},
                files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
                data={"hold": "1", "lane": "evidence"},
            )
    return asyncio.run(send())


def _same_named_evidence_sends(upload_env, tmp_path, payloads, prepare):  # noqa: F811
    """Send each payload as `image.jpg` through `prepare`; return the receipt of each arrival save."""
    receipts = []
    for index, payload in enumerate(payloads):
        file = tmp_path / str(index) / "image.jpg"
        file.parent.mkdir()
        file.write_bytes(payload)
        receipt = prepare(len(payload), file)
        assert receipt["hash"] == hashlib.sha256(payload).hexdigest(), receipt
        receipts.append(receipt)
    return receipts


def test_two_same_named_evidence_uploads_keep_both_files(upload_env, tmp_path):  # noqa: F811
    """A second same-name arrival save stores under the renamed file, not a failed or replaced one."""
    payloads = [b"first image bytes\n", b"second image bytes\n"]

    def prepare(size, file):
        reply = _save_evidence(upload_env, upload={"filename": "image.jpg", "size_bytes": size})
        sent = _send_once(upload_env, reply, file)
        assert sent.status_code == 201, sent.text
        return sent.json()["diagnostics"]["receipt"]

    first, second = _same_named_evidence_sends(upload_env, tmp_path, payloads, prepare)
    assert first["stored_path"].endswith("image.jpg"), first
    assert "image-" in Path(second["stored_path"]).name and second["stored_path"].endswith(".jpg"), second


def test_two_same_named_scope_ticket_uploads_keep_both_files(upload_env, tmp_path):  # noqa: F811
    """The same through an `upload_files` scope ticket's destination save on arrival."""
    payloads = [b"first image bytes\n", b"second image bytes\n"]

    def prepare(size, file):
        vault, who, *_ = upload_env
        with principal.request_scope(who):
            ticket = commands.op_transfer_artifact(
                vault, operation="upload", lane="evidence", scope="Test", category="Audio",
                filename="image.jpg", size_bytes=size)
        sent = _send_ticket(upload_env, ticket, file)
        assert sent.status_code == 201, sent.text
        return sent.json()

    first, second = _same_named_evidence_sends(upload_env, tmp_path, payloads, prepare)
    assert first["stored_path"].endswith("image.jpg"), first
    assert "image-" in Path(second["stored_path"]).name and second["stored_path"].endswith(".jpg"), second


def _invoke_upload_save(upload_env, which, source_schema=None, **arguments):  # noqa: F811
    """One save with `upload` through `invoke_command` under a shared implicit retry scope."""
    from exomem import writer_lease

    vault, who, *_ = upload_env
    if which == "source":
        command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "capture_source")
        arguments = {"title": "Held recording", "source_kind": "session",
                     "source_schema": source_schema, **arguments}
    else:
        command = next(c for c in commands.PRODUCT_COMMANDS if c.name == "preserve_artifacts")
        arguments = {"scope": "Test", "category": "Audio", **arguments}
    with principal.request_scope(who):
        return writer_lease.invoke_command(
            command, vault, implicit_idempotency_scope="principal:abc", **arguments)


@pytest.mark.parametrize("which", ["source", "evidence"])
@pytest.mark.parametrize("size_bytes", [None, 4], ids=["claim", "ticket"])
def test_identical_upload_calls_under_one_scope_issue_two_credentials(
        upload_env, source_schema, which, size_bytes):  # noqa: F811
    """A repeat call under one implicit retry scope issues a fresh credential, not a replay."""
    upload = {"filename": "x.bin"}
    if size_bytes is not None:
        upload["size_bytes"] = size_bytes
    first = _invoke_upload_save(upload_env, which, source_schema, upload=dict(upload))
    second = _invoke_upload_save(upload_env, which, source_schema, upload=dict(upload))
    key = "token" if size_bytes is not None else "claim"
    assert first["diagnostics"][key] != second["diagnostics"][key]


def test_two_same_named_files_through_invoke_command_keep_both_files(upload_env, tmp_path):  # noqa: F811
    """End to end under one implicit scope: each upload call mints its own ticket and saves its file."""
    payloads = [b"first image bytes\n", b"second image bytes\n"]

    def prepare(size, file):
        reply = _invoke_upload_save(upload_env, "evidence",
                                    upload={"filename": "image.jpg", "size_bytes": size})
        sent = _send_once(upload_env, reply, file)
        assert sent.status_code == 201, sent.text
        return sent.json()["diagnostics"]["receipt"]

    first, second = _same_named_evidence_sends(upload_env, tmp_path, payloads, prepare)
    assert first["stored_path"].endswith("image.jpg"), first
    assert "image-" in Path(second["stored_path"]).name and second["stored_path"].endswith(".jpg"), second


def test_an_upload_call_keeps_no_credential_in_the_idempotency_store(
        upload_env, source_schema):  # noqa: F811
    """An issued claim or ticket never rests in `writer-lease/idempotency-*.sqlite`."""
    import sqlite3

    from exomem import writer_lease

    ticket_reply = _invoke_upload_save(upload_env, "evidence",
                                       upload={"filename": "x.bin", "size_bytes": 4})
    claim_reply = _invoke_upload_save(upload_env, "source", source_schema,
                                      upload={"filename": "y.bin"})
    secrets = (ticket_reply["diagnostics"]["token"], claim_reply["diagnostics"]["claim"])
    path = writer_lease.get_manager().idempotency.path
    with sqlite3.connect(path) as store:
        rows = store.execute("select key, digest, state, result, arguments from mutations").fetchall()
    for row in rows:
        for cell in row:
            if cell is None:
                continue
            haystack = cell if isinstance(cell, str) else bytes(cell).decode("utf-8", "ignore")
            for secret in secrets:
                assert secret not in haystack, row


def test_claims_share_the_live_handoff_cap_and_the_exchange_is_admitted_at_it(
        upload_env, source_schema, monkeypatch):  # noqa: F811
    from exomem import held_uploads

    monkeypatch.setattr(held_uploads, "HOLD_MAX_COUNT", 1)
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    # A claim holds a seat like a ticket: at the cap, the next issue is refused.
    with pytest.raises(ValueError, match="UPLOAD_HANDOFF_QUOTA"):
        _save_source(upload_env, source_schema, upload={"filename": "y.bin"})

    async def exchange():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(upload_handoff.CLAIM_PATH,
                                     data={"claim": reply["diagnostics"]["claim"], "size_bytes": "4"})

    # Its own claim is admitted at the cap: the claim's seat becomes the minted ticket's.
    exchanged = asyncio.run(exchange())
    assert exchanged.status_code == 201, exchanged.text


def test_a_non_owners_over_cap_exchange_is_refused_and_the_claim_restored(
        upload_env, source_schema):  # noqa: F811
    vault, who, *_ = upload_env
    with principal.request_scope(replace(who, remote_owner=False)):
        reply = commands.op_capture_source(
            vault, source_schema=source_schema, title="Held recording", source_kind="session",
            upload={"filename": "x.bin"})
    claim = reply["diagnostics"]["claim"]

    async def exchange(size: int):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_env[-1]), base_url="https://capture.example",
        ) as client:
            return await client.post(upload_handoff.CLAIM_PATH,
                                     data={"claim": claim, "size_bytes": str(size)})

    over_cap = asyncio.run(exchange(upload_sessions.ticket_request_max_bytes() + 1))
    assert over_cap.status_code != 201
    assert upload_handoff.EXCHANGE_TOKEN_HEADER not in over_cap.headers
    # A refused issue restores the claim, which a within-cap exchange still spends.
    assert asyncio.run(exchange(4)).status_code == 201


def test_the_egress_scrubber_leaves_the_replys_token_placements_unchanged(
        upload_env, source_schema):  # noqa: F811
    from exomem.governance import egress

    vault = upload_env[0]
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin", "size_bytes": 4})
    token = reply["diagnostics"]["token"]

    # The line binds the ticket as a shell variable, `T=<token>`; the scrubber leaves it readable.
    filtered = egress.postfilter("capture_source", reply, vault)
    assert token in filtered["send"]["shell"]

    # The page link a person without a shell opens carries the same token after `#`.
    page = {"next": [{"step": "page", "url": "https://capture.example/upload/send#" + token}]}
    filtered_page = egress.postfilter("upload_files", page, vault)
    assert token in filtered_page["next"][0]["url"]


@needs_shell
def test_the_line_says_one_plain_sentence_when_the_file_is_missing(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
        rc, output = _run_line(reply["send"]["shell"], listener, file=str(tmp_path / "gone.bin"))
    assert rc != 0, output
    assert output.strip().startswith("Not sent:")


@needs_shell
def test_the_line_says_one_plain_sentence_when_the_server_is_unreachable(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: "http://127.0.0.1:1/upload")
    reply = _save_source(upload_env, source_schema, upload={"filename": "x.bin"})
    done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                          capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    assert output.strip().splitlines()[0].startswith("Not sent:")


def _cut_curl_env(tmp_path, monkeypatch, *, fail_arg: str):
    """A PATH whose `curl` fails exactly one request carrying `fail_arg`, as a cut that loses its answer."""
    real_curl = shutil.which("curl")
    tools = tmp_path / "bin"
    tools.mkdir()
    marker = tmp_path / "cut-done"
    wrapper = tools / "curl"
    wrapper.write_text(
        '#!/bin/sh\n'
        'for arg in "$@"; do\n'
        f'    if [ "$arg" = "{fail_arg}" ] && [ ! -f "{marker}" ]; then : > "{marker}"; exit 28; fi\n'
        'done\n'
        f'exec "{real_curl}" "$@"\n'
    )
    wrapper.chmod(0o755)
    return marker, {**os.environ, "TMPDIR": str(tmp_path / "scratch"),
                    "PATH": str(tools) + os.pathsep + os.environ["PATH"]}


def _committed_sessions(vault) -> int:
    """How many upload sessions on this vault reached a committed state."""
    from exomem import private_state

    committed = 0
    for dirname in (upload_sessions.STORE_DIRNAME, upload_sessions.SOURCE_STORE_DIRNAME):
        store = private_state.store(vault, dirname)
        if not store.exists():
            continue
        for meta in (*store.glob("*.json"), *store.glob("receipts/*.json")):
            if json.loads(meta.read_text()).get("state") == upload_sessions.COMMITTED:
                committed += 1
    return committed


@needs_shell
def test_a_cut_parts_send_resumes_at_the_recorded_offset(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """A cut that drops one PATCH's answer: the same line run again resumes at the server's offset."""
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(48 * 1024))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 16 * 1024)
    payload = b"".join(hashlib.sha256(index.to_bytes(4, "big")).digest() for index in range(2200))
    file = tmp_path / "large.bin"
    file.write_bytes(payload)
    marker, env = _cut_curl_env(tmp_path, monkeypatch, fail_arg="PATCH")
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
        line = reply["send"]["shell"].replace("<file>", str(file))
        cut = subprocess.run(["sh", "-c", line], env=env, capture_output=True, text=True, timeout=120)
        assert cut.returncode != 0 and marker.exists(), cut.stdout + cut.stderr
        # The rerun skips the spent claim's exchange and resumes the send at the recorded offset.
        done = subprocess.run(["sh", "-c", line], env=env, capture_output=True, text=True, timeout=120)
        output = done.stdout + done.stderr
        assert done.returncode == 0, output

    vault = upload_env[0]
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output
    assert _committed_sessions(vault) == 1


@needs_shell
def test_a_refused_one_send_ticket_is_sent_again_on_rerun(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """A send that kept nothing puts the ticket back; the same line run again sends the file."""
    from exomem import media_store

    refused = {"done": False}

    def refuse_once(vault_root, file_bytes, filename, lane, **kwargs):
        if kwargs.get("before_body") is False and not refused["done"]:
            refused["done"] = True
            return "the allowance is full"
        return None

    monkeypatch.setattr(media_store, "upload_refusal", refuse_once)
    payload = b"send me twice"
    file = tmp_path / "x.bin"
    file.write_bytes(payload)
    env = {**os.environ, "TMPDIR": str(tmp_path / "scratch")}
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
        line = reply["send"]["shell"].replace("<file>", str(file))
        subprocess.run(["sh", "-c", line], env=env, capture_output=True, text=True, timeout=60)
        assert refused["done"], "the first send was not refused"
        # The refusal restored the ticket; the rerun skips the spent claim's exchange and sends again.
        done = subprocess.run(["sh", "-c", line], env=env, capture_output=True, text=True, timeout=60)
        output = done.stdout + done.stderr
        assert done.returncode == 0, output

    vault = upload_env[0]
    digest = hashlib.sha256(payload).hexdigest()
    stored = [p for p in vault.rglob("*") if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == digest]
    assert stored, output


@needs_shell
def test_a_refused_send_prints_the_outcome_sentence_and_exits_non_zero(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """An allowance refusal answers non-2xx: the line prints its outcome first, not a raw body."""
    from exomem import media_store

    monkeypatch.setattr(
        media_store, "upload_refusal",
        lambda *args, **kwargs: None if kwargs.get("before_body") else "the allowance is full")
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    first = output.splitlines()[0] if output.splitlines() else ""
    assert done.returncode != 0, output
    assert first.startswith("Not sent:") and "allowance is full" in first, output
    assert not first.startswith("{"), output


@needs_shell
def test_an_empty_refusal_body_prints_the_fixed_sentence(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """A 4xx with no body after bytes moved cannot say nothing was kept: the outcome is not known."""
    from starlette.applications import Starlette
    from starlette.responses import Response
    from starlette.routing import Route

    async def refuse(request):
        return Response(status_code=403)

    app = Starlette(routes=[Route("/upload", refuse, methods=["POST"])])
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    with _listening(app) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[0] == "Whether it was saved is not known yet.", output


@needs_shell
def test_a_save_error_on_arrival_says_the_outcome_is_not_known(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """A save that raises after the hold answers a 500: the line never claims nothing was kept."""
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})
        name = reply["diagnostics"]["status"]

        def broken(*_args, **_kwargs):
            raise RuntimeError("the save's worker went away")

        monkeypatch.setattr(server_transfer, "_save_bound_on_arrival", broken)
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[0] == "Whether it was saved is not known yet.", output
    assert "Nothing was kept" not in output
    vault, who, *_ = upload_env
    with principal.request_scope(who):
        state = commands.op_transfer_artifact(vault, operation="status", status=name)
    assert "unknown" in json.dumps(state)


@needs_shell
def test_a_gateway_answer_after_bytes_moved_says_the_outcome_is_not_known(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """A gateway's own 5xx body is no Evermatter refusal: the outcome stays unknown."""
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def gateway(request):
        await request.body()
        return JSONResponse({"error": "timeout"}, status_code=504)

    app = Starlette(routes=[Route("/upload", gateway, methods=["POST"])])
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    with _listening(app) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[0] == "Whether it was saved is not known yet.", output
    assert "Nothing was kept" not in output


@needs_shell
def test_a_spent_ticket_on_rerun_reports_the_uploads_status(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """A curl that runs the send then exits 28: the rerun reads the status, and one save landed."""
    real_curl = shutil.which("curl")
    tools = tmp_path / "bin"
    tools.mkdir()
    marker = tmp_path / "cut-done"
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
        target = "http://{}:{}/upload".format(*listener)
        wrapper = tools / "curl"
        # The first send's curl completes its request, then dies before the line can read the answer.
        wrapper.write_text(
            '#!/bin/sh\n'
            'for arg in "$@"; do\n'
            f'    if [ "$arg" = "{target}" ] && [ ! -f "{marker}" ]; then '
            f': > "{marker}"; "{real_curl}" "$@"; exit 28; fi\n'
            'done\n'
            f'exec "{real_curl}" "$@"\n'
        )
        wrapper.chmod(0o755)
        env = {**os.environ, "TMPDIR": str(tmp_path / "scratch"),
               "PATH": str(tools) + os.pathsep + os.environ["PATH"]}
        line = reply["send"]["shell"].replace("<file>", str(file))
        cut = subprocess.run(["sh", "-c", line], env=env,
                             capture_output=True, text=True, timeout=120)
        assert cut.returncode != 0 and marker.exists(), cut.stdout + cut.stderr
        done = subprocess.run(["sh", "-c", line], env=env,
                              capture_output=True, text=True, timeout=120)
        output = done.stdout + done.stderr

    assert done.returncode != 0, output
    assert "can no longer be used" not in output
    assert "Not sent" not in output.splitlines()[0]
    assert reply["diagnostics"]["status"] in output
    # The send the cut line ran is the one save: the rerun's refused send adds none.
    vault = upload_env[0]
    sources = [p for p in vault.rglob("*held-recording*.md")]
    assert len(sources) == 1, output


def _curl_wrapper(tools: Path, target: str, body: str) -> None:
    """A `curl` that passes every call but the send's own URL to the real binary, and answers it `body`."""
    real_curl = shutil.which("curl")
    wrapper = tools / "curl"
    wrapper.write_text(
        '#!/bin/sh\n'
        'for arg in "$@"; do\n'
        f'    if [ "$arg" = "{target}" ]; then {body}; fi\n'
        'done\n'
        f'exec "{real_curl}" "$@"\n'
    )
    wrapper.chmod(0o755)


@needs_shell
def test_a_cut_send_with_no_byte_moved_says_the_sandbox_could_not_reach(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """Curl 56 with a size_upload of 0 proves nothing moved, so the could-not-reach sentence still holds."""
    tools = tmp_path / "bin"
    tools.mkdir()
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
        target = "http://{}:{}/upload".format(*listener)
        _curl_wrapper(tools, target, 'printf \'%s\' \'000 0\'; exit 56')
        env = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"]}
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              env=env, capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[0] == (
        "Not sent: this sandbox could not reach Evermatter. Nothing was kept."), output


@needs_shell
def test_a_cut_send_after_bytes_moved_says_the_outcome_is_not_known(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    """Curl 56 after the send carried the file is unknown, never 'could not reach' or 'nothing kept'."""
    tools = tmp_path / "bin"
    tools.mkdir()
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    real_curl = shutil.which("curl")
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema, upload={"filename": file.name})
        target = "http://{}:{}/upload".format(*listener)
        # The send's curl completes its request — size_upload is the file's bytes — then exits 56.
        _curl_wrapper(tools, target, f'"{real_curl}" "$@"; exit 56')
        env = {**os.environ, "PATH": str(tools) + os.pathsep + os.environ["PATH"]}
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              env=env, capture_output=True, text=True, timeout=120)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[0] == "Whether it was saved is not known yet.", output
    assert "could not reach" not in output and "Nothing was kept" not in output


@needs_shell
def test_an_unreachable_server_on_the_send_path_says_so(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: "http://127.0.0.1:1/upload")
    reply = _save_source(upload_env, source_schema,
                         upload={"filename": file.name, "size_bytes": file.stat().st_size})
    done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                          capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[0] == "Not sent: this sandbox could not reach Evermatter. Nothing was kept.", output


@needs_shell
def test_a_path_the_line_cannot_read_says_the_file_sentence(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    file.chmod(0)
    with _listening(upload_env[-1]) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              capture_output=True, text=True, timeout=60)
    output = done.stdout + done.stderr
    assert done.returncode != 0, output
    assert output.splitlines()[0] == "Not sent: the file was not found or could not be read. Nothing was kept.", output


def test_every_outcome_sentence_is_one_quote_free_line():
    """The line reads `outcome` with a sed cut, so the helper keeps `"` and `\\` out of it."""
    out = upload_handoff.outcome_sentence('a "quoted" \\ path\nwith\twhitespace')
    assert out == "a 'quoted' / path with whitespace"


def _stub_sessions_app(*, refuse_from: int):
    """The tus endpoints the served parts line calls: open, the offset read, one refused part, the settle read."""
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    state = {"offset": 0}

    async def create(request):
        return Response(status_code=201, headers={
            "Tus-Resumable": upload_sessions.TUS_VERSION,
            "Location": upload_sessions.SESSIONS_PATH + "/stub",
            upload_sessions.SECRET_HEADER: "stub-secret",
        })

    async def session(request):
        if request.method == "HEAD":
            return Response(headers={
                "Tus-Resumable": upload_sessions.TUS_VERSION,
                "Upload-Offset": str(state["offset"]),
            })
        if request.method == "GET":
            return JSONResponse({"state": "receiving", "offset": state["offset"], "length": 1})
        offset = int(request.headers.get("upload-offset", "-1"))
        if offset >= refuse_from:
            return JSONResponse({"code": "PART_REFUSED", "reason": "the part was refused"}, status_code=409)
        state["offset"] = offset + int(request.headers.get("content-length", "0"))
        return Response(headers={
            "Tus-Resumable": upload_sessions.TUS_VERSION,
            "Upload-Offset": str(state["offset"]),
        })

    return Starlette(routes=[
        Route(upload_sessions.SESSIONS_PATH, create, methods=["POST"]),
        Route(upload_sessions.SESSIONS_PATH + "/{session_id}", session,
              methods=["HEAD", "PATCH", "GET"]),
    ])


def _dropping_listener():
    """A loopback server that takes part of a POST's body, then hangs up without an answer."""
    import socket

    bound = socket.socket()
    bound.bind(("127.0.0.1", 0))
    bound.listen(8)

    def serve():
        while True:
            try:
                connection, _ = bound.accept()
            except OSError:
                return
            try:
                connection.settimeout(20)
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = connection.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                connection.recv(65536)
            except OSError:
                pass
            finally:
                connection.close()

    threading.Thread(target=serve, daemon=True).start()
    return bound


@needs_shell
def test_a_refused_part_prints_its_plain_sentence_first(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(8 * 1024))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 16 * 1024)
    file = tmp_path / "large.bin"
    file.write_bytes(b"x" * (40 * 1024))  # three parts, so the first part's refusal keeps nothing
    with _listening(_stub_sessions_app(refuse_from=0)) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})
        rc, output = _run_line(reply["send"]["shell"], listener, file=str(file))
    assert rc != 0, output
    assert output.startswith("Not sent: a part of the file could not be sent."), output
    assert "diagnostics:" in output


@needs_shell
def test_a_refused_last_part_says_the_outcome_is_not_known(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_UPLOAD_MAX_BYTES", str(8 * 1024))
    monkeypatch.setattr(upload_sessions, "PART_BYTES", 16 * 1024)
    file = tmp_path / "large.bin"
    file.write_bytes(b"x" * (20 * 1024))  # two parts; the last may have committed before the refusal
    with _listening(_stub_sessions_app(refuse_from=1)) as listener:
        monkeypatch.setattr(upload_handoff, "upload_endpoint",
                            lambda value: "http://{}:{}/upload".format(*listener))
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})
        rc, output = _run_line(reply["send"]["shell"], listener, file=str(file))
    assert rc != 0, output
    assert output.startswith("Whether it was saved is not known yet."), output


@needs_shell
def test_a_dropped_connection_after_bytes_moved_says_the_outcome_is_not_known(
        upload_env, tmp_path, monkeypatch, source_schema):  # noqa: F811
    file = tmp_path / "x.bin"
    file.write_bytes(b"data")
    listener = _dropping_listener()
    host, port = listener.getsockname()
    try:
        monkeypatch.setattr(upload_handoff, "upload_endpoint", lambda value: f"http://{host}:{port}/upload")
        reply = _save_source(upload_env, source_schema,
                             upload={"filename": file.name, "size_bytes": file.stat().st_size})
        done = subprocess.run(["sh", "-c", reply["send"]["shell"].replace("<file>", str(file))],
                              capture_output=True, text=True, timeout=60)
    finally:
        listener.close()
    output = done.stdout + done.stderr
    assert output.splitlines()[0] == "Whether it was saved is not known yet.", output

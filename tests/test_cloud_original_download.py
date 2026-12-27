"""A Cloud cell serves an exact original only to the path and login the gateway proved.

The gateway here is a stand-in that signs the same version-1 proof as the Substrate
gateway. Requests go through the cell's real HTTP app, so the bearer check, proof
verification, governance and range handling all run.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import string
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import httpx2
import pytest
from fastmcp.client.auth import OAuth
from mcp.shared.auth import AuthorizationCodeResult
from test_cloud_download_ticket import CONTRACT, EXAMPLE
from test_cloud_download_ticket import clock as clock
from test_cloud_upload_bridge import LOGIN_A, TOKEN, _mcp_origin, _run, _sign, _tool
from test_cloud_upload_bridge import cell as cell
from test_media_store import _configure, _offload, _preserved
from test_media_store import selected_store as selected_store
from test_upload_send_line import _command_findings

from evermatter import cloud_download_client, cloud_origin, media_store, privacy_log
from evermatter.cloud_download_client import CloudDownloadError
from evermatter.cloud_import_client import CloudImportClientConfig, add_endpoint_arguments
from evermatter.governance import scrubber
from evermatter.public_tools import DOWNLOAD_BATCH_MAX

CONTENT = "Speaker A: an exact original, long enough to slice. " * 40


def _proof(key, path, **overrides):
    claims = {"purpose": "download", "target_sha256": hashlib.sha256(path.encode()).hexdigest(), **overrides}
    return _sign(key, {**LOGIN_A, **claims}, "exomem-cloud-origin", 60)


def _headers(key, path, **extra):
    return {"authorization": f"Bearer {TOKEN}", "x-exomem-cloud-origin": _proof(key, path), **extra}


async def _get(client, path, headers):
    return await client.get(f"/download?path={quote(path, safe='')}", headers=headers)


def _preserved_original(vault):
    original = _preserved(vault)
    return original, original.relative_to(vault).as_posix()


@pytest.mark.parametrize("fault", ["other_path", "other_purpose", "no_proof", "neither"])
def test_a_wrong_proof_is_refused_before_any_byte_is_read(cell, monkeypatch, fault):
    key, app, vault = cell
    _, path = _preserved_original(vault)
    from evermatter import artifact_recovery

    def read(*args, **kwargs):
        raise AssertionError("a refused request must not resolve or read the path")

    monkeypatch.setattr(artifact_recovery, "stage", read)
    headers = {
        "other_path": _headers(key, path) | {"x-exomem-cloud-origin": _proof(key, "another/path.txt")},
        "other_purpose": _headers(key, path) | {"x-exomem-cloud-origin": _proof(key, path, purpose="mcp")},
        "no_proof": {"authorization": f"Bearer {TOKEN}"},
        "neither": {},
    }[fault]

    async def scenario(client):
        return await _get(client, path, headers)

    response = _run(app, scenario)
    assert response.status_code == 401
    assert response.json()["code"] == "DOWNLOAD_UNAVAILABLE"


def test_an_evicted_original_downloads_byte_identical_after_hydration(cell, selected_store):
    key, app, vault = cell
    original, path = _preserved_original(vault)
    expected = original.read_bytes()
    _offload(vault, original)
    assert media_store.evict(vault, original)
    assert not original.exists()

    proved = _headers(key, path)
    del proved["authorization"]
    response = _run(app, lambda client: _get(client, path, proved))
    assert response.status_code == 200, response.text
    assert response.content == expected
    assert response.headers["x-exomem-sha256"] == hashlib.sha256(expected).hexdigest()
    assert response.headers["repr-digest"] == f"sha-256=:{base64.b64encode(hashlib.sha256(expected).digest()).decode()}:"
    assert response.headers["x-exomem-size"] == str(len(expected))
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["cache-control"] == "no-store"


def test_an_unreachable_store_answers_retryable_unavailable(cell, selected_store):
    key, app, vault = cell
    original, path = _preserved_original(vault)
    _offload(vault, original)
    assert media_store.evict(vault, original)
    from pathlib import Path

    root = Path(selected_store[0]["root"])
    root.rename(root.with_name("offline-objects"))

    response = _run(app, lambda client: _get(client, path, _headers(key, path)))
    assert response.status_code == 503
    assert response.json()["code"] == "ORIGINAL_UNAVAILABLE"


def test_an_original_larger_than_the_hydration_capacity_is_refused_with_no_retry_hint(cell, selected_store):
    """Catches the route answering 503 ORIGINAL_UNAVAILABLE, which tells the gateway to retry a file that never fits."""
    key, app, vault = cell
    original, path = _preserved_original(vault)
    _offload(vault, original)
    assert media_store.evict(vault, original)
    _configure(selected_store, vault, max_temporary_bytes=10)

    response = _run(app, lambda client: _get(client, path, _headers(key, path)))

    assert response.json()["code"] == "MEDIA_HYDRATION_TOO_LARGE"
    assert response.status_code < 500 and "retry-after" not in response.headers


def test_a_range_request_returns_the_slice_with_the_whole_files_identity(cell):
    key, app, vault = cell
    original, path = _preserved_original(vault)
    data = original.read_bytes()

    async def scenario(client):
        part = await _get(client, path, _headers(key, path, range="bytes=10-29"))
        past_end = await _get(client, path, _headers(key, path, range=f"bytes={len(data)}-"))
        return part, past_end

    part, past_end = _run(app, scenario)
    assert part.status_code == 206 and part.content == data[10:30]
    assert part.headers["content-range"] == f"bytes 10-29/{len(data)}"
    assert part.headers["x-exomem-sha256"] == hashlib.sha256(data).hexdigest()
    assert part.headers["x-exomem-size"] == str(len(data))
    assert past_end.status_code == 416
    assert past_end.headers["x-exomem-size"] == str(len(data))


def test_a_busy_recovery_slot_answers_retryable_busy_not_not_found(cell):
    from evermatter import artifact_recovery

    key, app, vault = cell
    _, path = _preserved_original(vault)
    held = [artifact_recovery._SLOTS.acquire(blocking=False) for _ in range(2)]
    try:
        response = _run(app, lambda client: _get(client, path, _headers(key, path)))
    finally:
        for taken in held:
            if taken:
                artifact_recovery._SLOTS.release()
    assert response.status_code == 503 and response.json()["code"] == "ORIGINAL_BUSY"
    assert response.headers["retry-after"]


def test_repeated_range_headers_answer_416(cell):
    key, app, vault = cell
    _, path = _preserved_original(vault)
    headers = [("range", "bytes=0-1"), ("range", "bytes=5-6")]

    async def scenario(client):
        request = client.build_request("GET", f"/download?path={quote(path, safe='')}",
                                       headers=[*_headers(key, path).items(), *headers])
        return await client.send(request)

    assert _run(app, scenario).status_code == 416


def test_a_path_that_is_not_a_readable_original_answers_not_found(cell):
    key, app, vault = cell
    (vault / "plain.md").write_text("# a note, not a preserved original\n")
    missing = _run(app, lambda client: _get(client, "no/such/file.bin", _headers(key, "no/such/file.bin")))
    plain = _run(app, lambda client: _get(client, "plain.md", _headers(key, "plain.md")))
    assert (missing.status_code, plain.status_code) == (404, 404)
    assert missing.json() == plain.json()
    assert missing.json()["code"] == "ORIGINAL_NOT_FOUND"


def _cloud_tool_result(app, origin_headers, path):
    async def scenario(client):
        return await _tool(client, "download_files", {"pages": [path]}, origin_headers)

    return _run(app, scenario)


def _headers_with_app_origin(key, value="https://app.example.com"):
    return {**_mcp_origin(key, LOGIN_A), "x-exomem-app-origin": value}


def test_the_cloud_tool_returns_a_signed_in_download_link_for_a_person(cell):
    key, app, vault = cell
    original, path = _preserved_original(vault)
    data = original.read_bytes()

    result = _cloud_tool_result(app, _headers_with_app_origin(key), path)

    (handed,) = result["artifacts"]
    assert handed["artifact"] == {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                                  "file_name": "sample.txt", "mime_type": "text/plain",
                                  "mime_type_source": "filename"}
    # The reply holds the person's link and no command for the agent to run.
    assert "next_step" not in handed and not _command_findings(result) and "uvx" not in json.dumps(result)
    link = handed["link"]
    assert link.startswith("https://app.example.com/api/evermatter/cloud/download?")
    assert parse_qs(urlsplit(link).query)["path"] == [path]
    # Each line can be repeated to the person as it is: nothing in it speaks to the agent.
    for line in (result["outcome"], handed["outcome"]):
        assert "skill" not in line and "assistant" not in line.lower()


def test_a_gateway_that_sends_the_renamed_app_origin_header_still_gets_a_link(cell):
    # The gateway's header writers move to the x-evermatter- spelling; the link must not vanish then.
    key, app, vault = cell
    _, path = _preserved_original(vault)
    headers = {**_mcp_origin(key, LOGIN_A), "x-evermatter-app-origin": "https://app.example.com"}

    result = _cloud_tool_result(app, headers, path)

    (handed,) = result["artifacts"]
    assert handed["link"].startswith("https://app.example.com/api/evermatter/cloud/download?")


def test_the_links_path_query_round_trips_url_active_characters(cell):
    key, app, vault = cell
    path = _preserved(vault, filename="a+b%&# c.txt").relative_to(vault).as_posix()
    assert all(mark in path for mark in ("+", "%", "&", "#", " "))

    result = _cloud_tool_result(app, _headers_with_app_origin(key), path)

    (handed,) = result["artifacts"]
    assert parse_qs(urlsplit(handed["link"]).query)["path"] == [path]


def test_no_link_without_the_app_origin_header(cell):
    """Without the gateway's header the reply is the descriptor and an outcome that names no command or link."""
    key, app, vault = cell
    original, path = _preserved_original(vault)
    data = original.read_bytes()

    result = _cloud_tool_result(app, _mcp_origin(key, LOGIN_A), path)

    (handed,) = result["artifacts"]
    assert handed["artifact"] == {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                                  "file_name": "sample.txt", "mime_type": "text/plain",
                                  "mime_type_source": "filename"}
    assert "next_step" not in handed and "cloud download" not in json.dumps(result)
    assert "link" not in handed and "deliveries" not in result
    assert "http" not in json.dumps(result)


@pytest.mark.parametrize("origin", ["http://app.example.com", "https://app.example.com/downloads",
                                    "https://app.example.com/?from=chat", "https://app example.com"],
                         ids=["not-https", "with-path", "with-query", "space-in-host"])
def test_no_link_when_the_declared_origin_is_not_an_https_origin(cell, origin):
    key, app, vault = cell
    _, path = _preserved_original(vault)

    result = _cloud_tool_result(app, _headers_with_app_origin(key, origin), path)

    (handed,) = result["artifacts"]
    assert "link" not in handed and "http" not in json.dumps(handed)


def test_no_link_on_a_cell_where_the_upload_bridge_is_off(cell, monkeypatch):
    """The link exists only where the bridge serves: `download_files` itself is gated the same way."""
    key, app, vault = cell
    _, path = _preserved_original(vault)
    monkeypatch.setattr(cloud_origin, "upload_enabled", lambda: False)

    result = _cloud_tool_result(app, _headers_with_app_origin(key), path)

    (handed,) = result["artifacts"]
    assert "link" not in handed and "http" not in json.dumps(handed)


def _headers_with_key(key):
    return {**_headers_with_app_origin(key), CONTRACT["key_header"]: EXAMPLE["header_value"]}


def _ticket_of(path):
    mac = hmac.new(bytes.fromhex(EXAMPLE["key_hex"]), path.encode(), hashlib.sha256).hexdigest()
    return f"{CONTRACT['ticket_prefix']}{EXAMPLE['payload'].encode().hex()}:{mac}"


def test_the_contracts_header_and_path_give_the_contracts_address_and_ticket(cell, clock):
    key, app, vault = cell
    path = _preserved(vault, filename=EXAMPLE["path"].rsplit("/", 1)[-1]).relative_to(vault).as_posix()
    assert path == EXAMPLE["path"] and LOGIN_A["resource"] == EXAMPLE["resource"]
    clock.seconds += 100.25

    async def scenario(client):
        return [await _tool(client, "download_files", {"pages": [path]}, headers)
                for headers in (_headers_with_key(key), _headers_with_app_origin(key))]

    with_key, without = _run(app, scenario)

    (handed,) = with_key["artifacts"]
    assert handed["fetch"] == {"url": EXAMPLE["fetch_url"], "ticket": EXAMPLE["fetch_ticket"], "valid_for_seconds": 799,
                               "use": cloud_origin.FETCH_PLACE}
    # The reply for the agent's shell names no command, and what the person may read holds no ticket.
    assert not _command_findings(with_key)
    mac = EXAMPLE["mac_hex"]
    assert mac not in with_key["outcome"] and mac not in handed["outcome"] and mac not in handed["link"]
    assert json.dumps(with_key).count(mac) == 1
    # Everything else equals the reply of a release that has no `fetch`.
    del handed["fetch"]
    assert with_key == without


def test_each_file_of_a_batch_has_its_own_ticket_and_the_time_left_when_the_batch_ends(cell, clock, monkeypatch):
    """Defects this prevents: a ticket that opens a second file, and a life counted from before a slow fetch."""
    from evermatter import artifact_recovery

    key, app, vault = cell
    paths = [_preserved(vault, filename=name).relative_to(vault).as_posix() for name in ("one.txt", "two.txt")]
    real, slow = artifact_recovery.describe, 0

    def describe(*args, **kwargs):
        found = real(*args, **kwargs)
        clock.seconds += slow
        return found

    monkeypatch.setattr(artifact_recovery, "describe", describe)

    async def scenario(client):
        nonlocal slow
        replies = []
        for seconds in (0, 200, 450):
            slow = seconds
            clock.seconds = EXAMPLE["signed_at"]
            pages = [paths[0], "Evidence/missing.txt", paths[1]]
            replies.append(await _tool(client, "download_files", {"pages": pages}, _headers_with_key(key)))
        return replies

    quick, later, too_late = _run(app, scenario)

    for reply, left in ((quick, 900), (later, 500)):
        first, refused, second = reply["artifacts"]
        assert "error" in refused and "fetch" not in refused
        for handed, path in ((first, paths[0]), (second, paths[1])):
            assert handed["fetch"]["ticket"] == _ticket_of(path)
            assert parse_qs(urlsplit(handed["fetch"]["url"]).query)["path"] == [path]
            assert handed["fetch"]["valid_for_seconds"] == left
        assert first["fetch"]["ticket"] != second["fetch"]["ticket"]
    # The key ran out while the second file was read: no file carries a dead ticket, and each keeps its link.
    assert "fetch" not in json.dumps(too_late)
    assert [handed["link"] for handed in too_late["artifacts"] if "link" in handed] == [
        handed["link"] for handed in quick["artifacts"] if "link" in handed]
    assert too_late["outcome"] == quick["outcome"]


def test_no_fetch_on_a_cell_where_the_upload_bridge_is_off(cell, clock, monkeypatch):
    key, app, vault = cell
    _, path = _preserved_original(vault)
    monkeypatch.setattr(cloud_origin, "upload_enabled", lambda: False)

    result = _cloud_tool_result(app, _headers_with_key(key), path)

    assert result["artifacts"][0]["artifact"]["path"] == path
    assert "fetch" not in json.dumps(result)


def test_no_fetch_for_a_path_that_the_scrubber_reads_as_a_credential(cell, clock):
    """Defect this prevents: `fetch` whose address is the scrubber's notice, which the agent then runs the block with."""
    key, app, vault = cell
    path = _preserved(vault, filename="token=" + "abcd" * 5 + ".txt").relative_to(vault).as_posix()

    result = _cloud_tool_result(app, _headers_with_key(key), path)

    (handed,) = result["artifacts"]
    assert handed["link"] == scrubber.NOTICE
    assert "fetch" not in json.dumps(result)


def test_neither_the_ticket_nor_its_key_reaches_a_log_an_error_or_a_file(cell, clock, tmp_path, monkeypatch, caplog):
    key, app, vault = cell
    # A hosted cell blanks most records. Without that, each record stands here as its author wrote it.
    monkeypatch.setattr(privacy_log, "_redact_for_hosted_cell", lambda record: record)
    _, path = _preserved_original(vault)
    caplog.set_level(logging.DEBUG)
    reply = _cloud_tool_result(app, _headers_with_key(key), path)
    refused = _cloud_tool_result(app, _headers_with_key(key), "Evidence/missing.txt")

    ticket = reply["artifacts"][0]["fetch"]["ticket"]
    secrets = (EXAMPLE["key_hex"], ticket.rsplit(":", 1)[1])
    raw = repr(bytes.fromhex(EXAMPLE["key_hex"]))
    assert ticket == _ticket_of(path)
    assert "error" in refused["artifacts"][0] and not any(secret in json.dumps(refused) for secret in secrets)
    assert caplog.records
    for record in caplog.records:
        seen = f"{record.getMessage()} {vars(record)}"
        assert not any(secret in seen for secret in (*secrets, raw)), record.name
    folders = {vault, tmp_path, Path(os.environ["EVERMATTER_STATE_ROOT"])}
    files = [file for folder in folders for file in folder.rglob("*") if file.is_file()]
    assert any(file.is_relative_to(os.environ["EVERMATTER_STATE_ROOT"]) for file in files)
    for file in files:
        data = file.read_bytes()
        assert not any(secret.encode() in data or bytes.fromhex(secret) in data for secret in secrets), file


DATA = b"an exact original " * 500
DIGEST = hashlib.sha256(DATA).hexdigest()
CONFIG = CloudImportClientConfig("https://cloud.example/mcp", "https://cloud.example")


def _client_for(handler):
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler), headers={"authorization": "Bearer example-session"})


class _Chunks(httpx2.AsyncByteStream):
    """A body that arrives as a real stream, whatever length its headers declared."""

    def __init__(self, data: bytes):
        self.data = data

    async def __aiter__(self):
        yield self.data


def _served(body=DATA):
    headers = {"x-exomem-sha256": DIGEST, "x-exomem-size": str(len(DATA)), "content-length": str(len(DATA)),
               "content-disposition": "attachment; filename*=utf-8''sample.txt"}
    return httpx2.Response(200, headers=headers, stream=_Chunks(body))


def _fetch(tmp_path, response, path="Archive/sample.txt"):
    seen = []

    def handler(request):
        seen.append(request)
        return response

    outcome = asyncio.run(_capture(cloud_download_client.download_original(
        CONFIG, path, tmp_path / "out", api=_client_for(handler))))
    return outcome, seen


async def _capture(coroutine):
    try:
        return await coroutine
    except CloudDownloadError as error:
        return error


def test_the_cli_keeps_a_file_only_when_size_and_digest_verify(tmp_path):
    result, seen = _fetch(tmp_path, _served())
    assert result == {"path": str(tmp_path / "out" / "sample.txt"), "bytes": len(DATA), "sha256": DIGEST}
    assert (tmp_path / "out" / "sample.txt").read_bytes() == DATA
    assert str(seen[0].url) == "https://cloud.example/download?path=Archive%2Fsample.txt"
    assert list((tmp_path / "out").glob(".exomem-download-*")) == []


@pytest.mark.parametrize(("response", "code"), [
    (_served(DATA[:-1] + b"X"), "DIGEST_MISMATCH"),
    (_served(DATA[:-5]), "SIZE_MISMATCH"),
    (httpx2.Response(302, headers={"location": "https://elsewhere.example/blob"}), "DOWNLOAD_REDIRECTED"),
    (httpx2.Response(404, json={"code": "ORIGINAL_NOT_FOUND"}), "ORIGINAL_NOT_FOUND"),
], ids=["tampered", "truncated", "redirect", "refused"])
def test_the_cli_leaves_no_file_after_a_bad_answer(tmp_path, response, code):
    result, _ = _fetch(tmp_path, response)
    assert isinstance(result, CloudDownloadError) and result.code == code
    assert list((tmp_path / "out").iterdir()) == []


def test_the_cli_keeps_an_existing_file_unless_told_to_overwrite(tmp_path, capsys, monkeypatch):
    from evermatter.__main__ import main as exomem_main

    real = cloud_download_client.download_original
    monkeypatch.setattr(cloud_download_client, "download_original",
                        lambda config, path, out, api=None, overwrite=False: real(config, path, out, api=_client_for(lambda r: _served()), overwrite=overwrite))
    existing = tmp_path / "sample.txt"
    existing.write_bytes(b"mine")
    argv = ["cloud", "download", "--out", str(tmp_path),
            "--mcp-url", "https://cloud.example/mcp", "--api-base-url", "https://cloud.example"]
    argv_path = ["--", "Archive/sample.txt"]
    assert exomem_main([*argv, *argv_path]) == 1
    refusal = json.loads(capsys.readouterr().out)
    assert refusal["error"] == "FILE_EXISTS" and str(existing) in refusal["message"]
    assert existing.read_bytes() == b"mine" and [p.name for p in tmp_path.iterdir()] == ["sample.txt"]
    assert exomem_main([*argv, "--overwrite", *argv_path]) == 0
    assert existing.read_bytes() == DATA


def test_the_cli_main_prints_json_and_is_wired_under_cloud(tmp_path, capsys, monkeypatch):
    from evermatter.__main__ import main as exomem_main

    real = cloud_download_client.download_original
    monkeypatch.setattr(cloud_download_client, "download_original",
                        lambda config, path, out, api=None, overwrite=False: real(config, path, out, api=_client_for(lambda r: _served()), overwrite=overwrite))
    code = exomem_main(["cloud", "download", "Archive/sample.txt", "--out", str(tmp_path),
                        "--mcp-url", "https://cloud.example/mcp", "--api-base-url", "https://cloud.example"])
    assert code == 0
    assert json.loads(capsys.readouterr().out)["sha256"] == DIGEST



def _serve_cli(monkeypatch, serve=lambda request: _served()):
    """Point `evermatter cloud download` at a stand-in gateway; returns its requests and the sign-ins it set up."""
    seen, sign_ins = [], []

    def handler(request):
        seen.append(request)
        return serve(request)

    def signed_in(config, oauth=None):
        sign_ins.append(config)
        return _client_for(handler)

    monkeypatch.setattr(cloud_download_client, "authorized_api_client", signed_in)
    return seen, sign_ins


def _original(content, name):
    headers = {"x-exomem-sha256": hashlib.sha256(content).hexdigest(), "x-exomem-size": str(len(content)),
               "content-length": str(len(content)),
               "content-disposition": "attachment; filename*=utf-8''" + quote(name, safe="")}
    return httpx2.Response(200, headers=headers, stream=_Chunks(content))


ENDPOINTS = ["--mcp-url", "https://cloud.example/mcp", "--api-base-url", "https://cloud.example"]
ROUTE = "https://app.example.com/api/evermatter/cloud/download"


def _link(path):
    return f"{ROUTE}?path={quote(path, safe='')}"


def _cli(out, *arguments):
    from evermatter.__main__ import main as exomem_main

    return exomem_main(["cloud", "download", *ENDPOINTS, "--out", str(out), *arguments])


def _links(*links):
    return [part for link in links for part in ("--link", link)]


def _reports(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def _files(folder):
    return sorted(item for item in folder.rglob("*") if item.is_file())


def test_several_links_are_fetched_under_one_sign_in_and_a_failed_file_stops_no_other(tmp_path, capsys, monkeypatch):
    """Defect this prevents: a sign-in for each file, or one bad file that costs the rest."""
    first, second = b"first original", b"second original"
    answers = {
        "Archive/a/notes.txt": lambda: _original(first, "notes.txt"),
        "Archive/gone.txt": lambda: httpx2.Response(404, json={"code": "ORIGINAL_NOT_FOUND"}),
        "Archive/b/notes.txt": lambda: _original(second, "notes.txt"),
    }
    seen, sign_ins = _serve_cli(monkeypatch, lambda request: answers[request.url.params["path"]]())

    assert _cli(tmp_path, *_links(*map(_link, answers))) == 1

    reports = _reports(capsys)
    assert [(report["file"], report["ok"], report.get("error")) for report in reports] == [
        (1, True, None), (2, False, "ORIGINAL_NOT_FOUND"), (3, True, None)]
    assert len(sign_ins) == 1 and len(seen) == 3
    # Two originals of one name are both kept, each in the folder that its digest names.
    kept = [Path(report["path"]) for report in reports if report["ok"]]
    assert kept == [tmp_path / hashlib.sha256(content).hexdigest()[:12] / "notes.txt" for content in (first, second)]
    assert [file.read_bytes() for file in kept] == [first, second]


def test_the_same_bytes_already_kept_count_as_success_and_other_bytes_are_never_replaced(tmp_path, capsys, monkeypatch):
    _serve_cli(monkeypatch)
    link = _links(_link("Archive/sample.txt"))
    target = tmp_path / DIGEST[:12] / "sample.txt"
    assert _cli(tmp_path, *link) == 0
    first = target.stat().st_ino
    capsys.readouterr()

    assert _cli(tmp_path, *link) == 0
    (report,) = _reports(capsys)
    assert report == {"ok": True, "file": 1, "path": str(target), "bytes": len(DATA), "sha256": DIGEST}
    assert target.stat().st_ino == first and _files(tmp_path) == [target]

    target.write_bytes(b"mine")
    assert _cli(tmp_path, *link) == 1
    (report,) = _reports(capsys)
    assert report["error"] == "FILE_EXISTS" and "--overwrite" not in report["message"]
    assert target.read_bytes() == b"mine" and _files(tmp_path) == [target]


def test_a_link_whose_bytes_do_not_match_the_digest_keeps_nothing(tmp_path, capsys, monkeypatch):
    _serve_cli(monkeypatch, lambda request: _served(DATA[:-1] + b"X"))

    assert _cli(tmp_path / "out", *_links(_link("Archive/sample.txt"))) == 1

    assert [report["error"] for report in _reports(capsys)] == ["DIGEST_MISMATCH"]
    assert list((tmp_path / "out").iterdir()) == []


def _breaks_off(error):
    """A body that stops after its first bytes."""

    class Broken(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield DATA[:4]
            raise error

    return Broken()


def _signing_in(monkeypatch, download, token=None):
    """The real sign-in library against a stand-in gateway, with only the browser and its callback cut out.

    Returns the paths requested and the browser sign-ins opened.
    """
    seen, prompts = [], []
    server = {"issuer": "https://cloud.example", "authorization_endpoint": "https://cloud.example/authorize",
              "token_endpoint": "https://cloud.example/token"}

    async def browser(self, url):
        prompts.append(url)

    async def callback(self):
        (state,) = parse_qs(urlsplit(prompts[-1]).query)["state"]
        return AuthorizationCodeResult(code="example-code", state=state)

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/download":
            return download(request) if "authorization" in request.headers else httpx2.Response(401)
        if request.url.path == "/.well-known/oauth-authorization-server":
            return httpx2.Response(200, json=server)
        if request.url.path == "/token":
            if token:
                return token(request)
            return httpx2.Response(200, json={"access_token": "example-session", "token_type": "Bearer",
                                              "expires_in": 3600})
        return httpx2.Response(404)

    monkeypatch.setattr(OAuth, "redirect_handler", browser)
    monkeypatch.setattr(OAuth, "callback_handler", callback)
    monkeypatch.setattr(cloud_download_client, "authorized_api_client", lambda config, oauth=None:
                        httpx2.AsyncClient(auth=oauth, transport=httpx2.MockTransport(handler)))
    return seen, prompts


def _results(capsys):
    """The result lines of a run of three links; the sign-in library logs to the same stream."""
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"ok"')]
    assert [report["file"] for report in reports] == [1, 2, 3]
    return [report.get("error") for report in reports]


def test_a_401_after_the_sign_in_stops_the_run(tmp_path, capsys, monkeypatch):
    seen, prompts = _signing_in(monkeypatch, lambda request: httpx2.Response(401))

    assert _cli(tmp_path, *_links(_link("a"), _link("b"), _link("c"))) == 1

    assert _results(capsys) == ["SIGN_IN_FAILED"] * 3
    # The unsigned request and its one retry; nothing is asked for the other files.
    assert len(prompts) == 1 and seen.count("/download") == 2


def test_a_later_401_opens_no_second_sign_in(tmp_path, capsys, monkeypatch):
    """Defect this prevents: the sign-in library opens the browser again for a later file on its own."""
    seen, prompts = _signing_in(
        monkeypatch, lambda request: _served() if request.url.params["path"] == "a" else httpx2.Response(401))

    assert _cli(tmp_path, *_links(_link("a"), _link("b"), _link("c"))) == 1

    assert _results(capsys) == [None, "SIGN_IN_FAILED", "SIGN_IN_FAILED"]
    assert len(prompts) == 1 and seen.count("/download") == 3


def test_a_token_request_that_fails_on_the_network_stops_the_run(tmp_path, capsys, monkeypatch):
    def offline(request):
        raise httpx2.ConnectError("example outage", request=request)

    seen, prompts = _signing_in(monkeypatch, lambda request: _served(), token=offline)

    assert _cli(tmp_path, *_links(_link("a"), _link("b"), _link("c"))) == 1

    assert _results(capsys) == ["SIGN_IN_FAILED"] * 3
    assert len(prompts) == 1 and seen.count("/token") == 1 and seen.count("/download") == 1


@pytest.mark.parametrize("arguments", [_links(_link("a"), _link("b")), ["--", "a"]], ids=["links", "vault-path"])
@pytest.mark.parametrize("step", ["nobody-signs-in", "the-server-refuses"])
def test_a_sign_in_that_does_not_finish_is_asked_for_once(tmp_path, capsys, monkeypatch, step, arguments):
    """The library raises a timeout inside a group, or a plain RuntimeError; both are the sign-in's."""
    wait = OAuth.callback_handler
    seen, prompts = _signing_in(monkeypatch, lambda request: _served())

    async def refused(self, url):
        raise RuntimeError("Unexpected authorization response: 500")

    if step == "nobody-signs-in":
        # The real wait for the browser, cut short.
        monkeypatch.setattr(OAuth, "callback_handler", wait)
        monkeypatch.setattr(cloud_download_client, "cloud_oauth", lambda config, provider: provider(
            mcp_url=config.mcp_url, client_id=config.oauth_client_id, callback_host="127.0.0.1",
            callback_port=None, callback_timeout=0.2))
    else:
        monkeypatch.setattr(OAuth, "redirect_handler", refused)

    assert _cli(tmp_path, *arguments) == 1

    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{"ok"')]
    assert [report["error"] for report in reports] == ["SIGN_IN_FAILED"] * (2 if arguments[0] == "--link" else 1)
    # The unsigned request only, and a browser that was opened at most once.
    assert len(prompts) == (step == "nobody-signs-in") and seen.count("/download") == 1


@pytest.mark.parametrize("error", [httpx2.ReadError("example outage"), httpx2.StreamClosed()],
                         ids=["network", "stream"])
def test_a_transfer_that_breaks_off_fails_only_its_own_file(tmp_path, capsys, monkeypatch, error):
    """Defect this prevents: a broken transfer is read as a failed sign-in and costs the files after it."""

    def serve(request):
        name = request.url.params["path"]
        # Different bytes for each file: bytes already kept count as success before the body is read.
        served = _original(name.encode() * 20, f"{name}.txt")
        if name != "b":
            return served
        return httpx2.Response(200, headers=served.headers, stream=_breaks_off(error))

    seen, _ = _serve_cli(monkeypatch, serve)

    assert _cli(tmp_path, *_links(_link("a"), _link("b"), _link("c"))) == 1

    assert _results(capsys) == [None, type(error).__name__, None] and len(seen) == 3
    assert not list(tmp_path.rglob("*.part"))


def test_more_links_than_one_reply_holds_are_refused_before_the_sign_in(tmp_path, capsys, monkeypatch):
    seen, sign_ins = _serve_cli(monkeypatch)
    links = [_link(f"Archive/{number}.txt") for number in range(DOWNLOAD_BATCH_MAX + 1)]

    with pytest.raises(SystemExit):
        _cli(tmp_path, *_links(*links))

    assert f"at most {DOWNLOAD_BATCH_MAX} links" in capsys.readouterr().err
    assert not seen and not sign_ins


@pytest.mark.parametrize(("link", "path"), [
    (f"{ROUTE}?path=Archive%2Fsample.txt", "Archive/sample.txt"),
    ("https://elsewhere.example:444/api/evermatter/cloud/download?path=Archive%2Fsample.txt", "Archive/sample.txt"),
    (f"{ROUTE}?path=Archive%2Fa%2Bb%26c%23%20d.txt", "Archive/a+b&c# d.txt"),
], ids=["link", "another-host", "url-active-characters"])
def test_the_cli_takes_only_the_path_of_a_link_and_signs_in_only_to_the_configured_gateway(
        tmp_path, capsys, monkeypatch, link, path):
    """Defect this prevents: a link whose host decides where the OAuth bearer goes."""
    seen, _ = _serve_cli(monkeypatch)

    assert _cli(tmp_path, "--link", link) == 0, capsys.readouterr().out

    assert [str(request.url) for request in seen] == [f"https://cloud.example/download?path={quote(path, safe='')}"]
    assert (tmp_path / DIGEST[:12] / "sample.txt").read_bytes() == DATA


@pytest.mark.parametrize("argument", ["Re: an archive/sample.txt", f"{ROUTE}?path=a"], ids=["a-colon", "a-link"])
def test_the_positional_argument_is_a_vault_path_and_nothing_else(tmp_path, capsys, monkeypatch, argument):
    seen, _ = _serve_cli(monkeypatch)

    assert _cli(tmp_path, "--", argument) == 0, capsys.readouterr().out

    assert [request.url.params["path"] for request in seen] == [argument]
    assert (tmp_path / "sample.txt").read_bytes() == DATA


@pytest.mark.parametrize("link", [
    "http://app.example.com/api/evermatter/cloud/download?path=a",
    "ftp://app.example.com/api/evermatter/cloud/download?path=a",
    "//app.example.com/api/evermatter/cloud/download?path=a",
    "https:/api/evermatter/cloud/download?path=a",
    "https://[app/api/evermatter/cloud/download?path=a",
    "https://app.example.com/download?path=a",
    ROUTE,
    f"{ROUTE}?path=",
    f"{ROUTE}?path=a&path=b",
    f"{ROUTE}?path=a&grant=b",
    f"{ROUTE}?path=a#b",
    f"{ROUTE}?path=%FF",
    "Archive/sample.txt",
    scrubber.NOTICE,
], ids=["http", "ftp", "no-scheme", "no-host", "bad-host", "another-route", "no-query", "empty-path", "second-path",
        "another-parameter", "fragment", "not-utf-8", "a-vault-path", "a-blanked-link"])
def test_the_cli_refuses_a_link_of_another_shape_before_it_signs_in(tmp_path, capsys, monkeypatch, link):
    seen, _ = _serve_cli(monkeypatch)

    assert _cli(tmp_path / "out", "--link", link) == 1

    assert _reports(capsys) == [{"ok": False, "file": 1, "error": "LINK_NOT_ACCEPTED",
                                 "message": "pass each download link exactly as the reply gives it"}]
    assert seen == [] and not (tmp_path / "out").exists()


@pytest.mark.parametrize("arguments", [
    [], ["a/path", "--link", f"{ROUTE}?path=a"], ["--overwrite", "--link", f"{ROUTE}?path=a"],
], ids=["neither", "both", "overwrite-by-link"])
def test_the_command_takes_a_vault_path_or_links_and_never_overwrites_by_link(tmp_path, monkeypatch, arguments):
    seen, sign_ins = _serve_cli(monkeypatch)

    with pytest.raises(SystemExit) as refused:
        _cli(tmp_path, *arguments)

    assert refused.value.code == 2 and seen == [] and sign_ins == []


def test_a_client_from_before_this_change_refuses_the_link_option_before_it_signs_in():
    """A skill may pin a release that has no `--link`. That release parses its arguments before it does anything
    else, and this is its parser."""
    released = argparse.ArgumentParser(prog="evermatter cloud download")
    released.add_argument("path")
    released.add_argument("--out", type=Path, default=Path("."))
    released.add_argument("--overwrite", action="store_true")
    add_endpoint_arguments(released)

    with pytest.raises(SystemExit) as refused:
        released.parse_args(["--out", "downloads", "--link", _link("Archive/sample.txt")])

    assert refused.value.code == 2


@pytest.mark.parametrize(("saved", "served_name", "kept"), [
    ("Evidence/-it's \"q\" $(touch pwned) `touch pwned` caf\u00e9 \u6771.txt",
     "-it's \"q\" $(touch pwned) `touch pwned` caf\u00e9 \u6771.txt",
     "-it's \"q\" $(touch pwned) `touch pwned` caf\u00e9 \u6771.txt"),
    ("Evidence/../../-up;&|.txt", "../../escaped.txt", "-up;&|.txt"),
    ("Evidence/line\nbreak.txt", "line\nbreak.txt", None),
], ids=["quotes-and-substitutions", "traversal", "newline"])
def test_a_hostile_saved_name_is_plain_text_in_each_address_and_stays_inside_the_output_folder(
        cell, clock, tmp_path, capsys, monkeypatch, saved, served_name, kept):
    """The reply's `link` and `fetch.url`, then the command-line client with that link."""
    from evermatter import artifact_recovery

    key, app, vault = cell
    _, path = _preserved_original(vault)
    # The vault's own writer strips some of these characters; a file that arrives another way may keep them.
    monkeypatch.setattr(artifact_recovery, "describe", lambda *args, **kwargs: {
        "path": saved, "sha256": DIGEST, "size": len(DATA), "file_name": saved.rsplit("/", 1)[-1],
        "mime_type": "text/plain", "mime_type_source": "filename"})

    (handed,) = _cloud_tool_result(app, _headers_with_key(key), path)["artifacts"]
    link = handed["link"]

    for address in (link, handed["fetch"]["url"]):
        assert set(address) <= set(string.ascii_letters + string.digits + "-._~:/?=%")
        assert parse_qs(urlsplit(address).query)["path"] == [saved]
    assert handed["fetch"]["ticket"] == _ticket_of(saved)

    def served():
        response = _served()
        response.headers["content-disposition"] = "attachment; filename*=utf-8''" + quote(served_name, safe="")
        return response

    _serve_cli(monkeypatch, lambda request: served())
    home, out = tmp_path / "home", tmp_path / "home" / "downloads"
    home.mkdir()
    status = _cli(out, "--link", link)
    report = json.loads(capsys.readouterr().out)

    files = _files(home)
    if kept is None:
        assert status == 1 and report["error"] == "FILE_NAME_UNAVAILABLE" and files == []
    else:
        assert status == 0 and files == [out / DIGEST[:12] / kept] and files[0].read_bytes() == DATA


def test_a_saved_name_that_looks_like_a_credential_has_its_link_blanked(cell):
    """A known limit, older than the download step: the output scrubber reads the decoded link and blanks all of
    it. The blanked value is no web address, so the skill treats the file as one without a link."""
    key, app, vault = cell
    name = string.ascii_uppercase[:12] + string.ascii_lowercase[12:24] + string.digits + ".pdf"
    path = _preserved(vault, filename=name).relative_to(vault).as_posix()

    result = _cloud_tool_result(app, _headers_with_app_origin(key), path)

    (handed,) = result["artifacts"]
    assert handed["link"] == scrubber.NOTICE and " " in handed["link"]
    assert "https" not in result["outcome"] and '"Export everything" under "Your data"' in result["outcome"]

"""A Cloud cell serves an exact original only to the path and login the gateway proved.

The gateway here is a stand-in that signs the same version-1 proof as the Substrate
gateway. Requests go through the cell's real HTTP app, so the bearer check, proof
verification, governance and range handling all run.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import shutil
import string
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import httpx2
import pytest
from test_cloud_upload_bridge import LOGIN_A, TOKEN, _mcp_origin, _run, _sign, _tool
from test_cloud_upload_bridge import cell as cell
from test_media_store import _configure, _offload, _preserved
from test_media_store import selected_store as selected_store
from test_upload_send_line import _command_findings

from evermatter import cloud_download_client, cloud_origin, media_store, package_skills
from evermatter.cloud_download_client import CloudDownloadError
from evermatter.cloud_import_client import CloudImportClientConfig
from evermatter.governance import scrubber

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



def _serve_cli(monkeypatch, response=_served):
    """Point `evermatter cloud download` at a stand-in gateway; returns the requests that it makes."""
    seen = []

    def handler(request):
        seen.append(request)
        return response()

    real = cloud_download_client.download_original
    monkeypatch.setattr(cloud_download_client, "download_original",
                        lambda config, path, out, api=None, overwrite=False: real(
                            config, path, out, api=_client_for(handler), overwrite=overwrite))
    return seen


ENDPOINTS = ["--mcp-url", "https://cloud.example/mcp", "--api-base-url", "https://cloud.example"]
ROUTE = "https://app.example.com/api/evermatter/cloud/download"


def _cli(out, argument):
    from evermatter.__main__ import main as exomem_main

    return exomem_main(["cloud", "download", *ENDPOINTS, "--out", str(out), "--", argument])


@pytest.mark.parametrize(("argument", "path"), [
    (f"{ROUTE}?path=Archive%2Fsample.txt", "Archive/sample.txt"),
    ("https://elsewhere.example:444/api/evermatter/cloud/download?path=Archive%2Fsample.txt", "Archive/sample.txt"),
    (f"{ROUTE}?path=Archive%2Fa%2Bb%26c%23%20d.txt", "Archive/a+b&c# d.txt"),
    ("Re: an archive/sample.txt", "Re: an archive/sample.txt"),
], ids=["link", "another-host", "url-active-characters", "a-plain-path-with-a-colon"])
def test_the_cli_takes_only_the_path_of_a_link_and_signs_in_only_to_the_configured_gateway(
        tmp_path, capsys, monkeypatch, argument, path):
    """Defect this prevents: a link whose host decides where the OAuth bearer goes, or a link read as a path."""
    seen = _serve_cli(monkeypatch)

    assert _cli(tmp_path, argument) == 0, capsys.readouterr().out

    assert [str(request.url) for request in seen] == [f"https://cloud.example/download?path={quote(path, safe='')}"]
    assert (tmp_path / "sample.txt").read_bytes() == DATA


@pytest.mark.parametrize("argument", [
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
], ids=["http", "ftp", "no-scheme", "no-host", "bad-host", "another-route", "no-query", "empty-path", "second-path",
        "another-parameter", "fragment", "not-utf-8"])
def test_the_cli_refuses_a_link_of_another_shape_before_it_signs_in(tmp_path, capsys, monkeypatch, argument):
    seen = _serve_cli(monkeypatch)

    assert _cli(tmp_path / "out", argument) == 1

    refusal = json.loads(capsys.readouterr().out)
    assert refusal == {"ok": False, "error": "LINK_NOT_ACCEPTED",
                       "message": "pass the download link exactly as the reply gives it, or a vault path"}
    assert seen == [] and not (tmp_path / "out").exists()


def _skill_command(release="9.9.9"):
    """The download command as the packaged skill writes it."""
    source = Path(cloud_download_client.__file__).parent / "_scaffold" / "_Schema" / "references" / "tools.md"
    text = package_skills.render_shipped_markdown(source.read_text(encoding="utf-8"), release)
    section = text.split("## Recover a stored original\n")[1].split("\n## ")[0]
    (block,) = [part.split("```")[0] for part in section.split("```sh\n")[1:]]
    return block.strip()


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None, reason="runs the skill's line with sh")
@pytest.mark.parametrize(("saved", "served_name", "kept"), [
    ("Evidence/-it's \"q\" $(touch pwned) `touch pwned` caf\u00e9 \u6771.txt",
     "-it's \"q\" $(touch pwned) `touch pwned` caf\u00e9 \u6771.txt",
     "-it's \"q\" $(touch pwned) `touch pwned` caf\u00e9 \u6771.txt"),
    ("Evidence/../../-up;&|.txt", "../../escaped.txt", "-up;&|.txt"),
    ("Evidence/line\nbreak.txt", "line\nbreak.txt", None),
], ids=["quotes-and-substitutions", "traversal", "newline"])
def test_a_hostile_saved_name_stays_one_quoted_word_and_inside_the_output_folder(
        cell, tmp_path, capsys, monkeypatch, saved, served_name, kept):
    """The reply's link, the skill's own line run by a real shell, then the client with what that line passed it."""
    from evermatter import artifact_recovery

    key, app, vault = cell
    _, path = _preserved_original(vault)
    # The vault's own writer strips some of these characters; a file that arrives another way may keep them.
    monkeypatch.setattr(artifact_recovery, "describe", lambda *args, **kwargs: {
        "path": saved, "sha256": DIGEST, "size": len(DATA), "file_name": saved.rsplit("/", 1)[-1],
        "mime_type": "text/plain", "mime_type_source": "filename"})

    (handed,) = _cloud_tool_result(app, _headers_with_app_origin(key), path)["artifacts"]
    link = handed["link"]

    assert set(link) <= set(string.ascii_letters + string.digits + "-._~:/?=%")
    assert parse_qs(urlsplit(link).query)["path"] == [saved]

    home, work, tools = tmp_path / "home", tmp_path / "work", tmp_path / "tools"
    for folder in (home, work, tools):
        folder.mkdir()
    launcher = tools / "uvx"
    launcher.write_text('#!/bin/sh\nprintf \'%s\\0\' "$@" >"$HOME/../argv"\n', encoding="utf-8")
    launcher.chmod(0o755)
    subprocess.run(["sh", "-c", _skill_command().replace("LINK", link)], cwd=work, check=True, timeout=30,
                   env={"HOME": str(home), "PATH": f"{tools}:/usr/bin:/bin"})
    argv = (tmp_path / "argv").read_text(encoding="utf-8").split("\0")[:-1]
    out = f"{home}/.evermatter/downloads"
    assert argv == ["evermatter@9.9.9", "cloud", "download", "--out", out, "--", link]
    assert list(work.iterdir()) == []

    def served():
        response = _served()
        response.headers["content-disposition"] = "attachment; filename*=utf-8''" + quote(served_name, safe="")
        return response

    _serve_cli(monkeypatch, served)
    from evermatter.__main__ import main as exomem_main

    status = exomem_main([*argv[1:3], *ENDPOINTS, *argv[3:]])
    report = json.loads(capsys.readouterr().out)

    files = sorted(item for item in home.rglob("*") if item.is_file())
    if kept is None:
        assert status == 1 and report["error"] == "FILE_NAME_UNAVAILABLE" and files == []
    else:
        assert status == 0 and files == [Path(out) / kept] and files[0].read_bytes() == DATA


def test_a_saved_name_that_looks_like_a_credential_has_its_link_blanked(cell):
    """A known limit, older than the download step: the output scrubber reads the decoded link and blanks all of
    it. The blanked value holds spaces, so the skill's rule runs nothing with it."""
    key, app, vault = cell
    name = string.ascii_uppercase[:12] + string.ascii_lowercase[12:24] + string.digits + ".pdf"
    path = _preserved(vault, filename=name).relative_to(vault).as_posix()

    (handed,) = _cloud_tool_result(app, _headers_with_app_origin(key), path)["artifacts"]

    assert handed["link"] == scrubber.NOTICE and " " in handed["link"]

"""`evermatter cloud export` keeps an archive only when it verifies, and never sends the bearer to storage."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import zipfile
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest

from evermatter import cloud_export_client, mutation_lock
from evermatter.cloud_export_client import CloudExportError
from evermatter.cloud_import_client import CloudImportClientConfig

EXPORT_ID = "6f1c2d3e-4a5b-4c6d-8e7f-0a1b2c3d4e5f"
ARCHIVE = b"PK-archive-bytes" * 64
LINK = "https://storage.example/exports/archive.zip?signature=secret-signature"
CONFIG = CloudImportClientConfig("https://cloud.example/mcp", "https://cloud.example")


class _Chunks(httpx2.AsyncByteStream):
    """A response body that arrives as a real stream, as storage sends it."""

    def __init__(self, data: bytes):
        self.data = data

    async def __aiter__(self):
        yield self.data


def _served(data: bytes, status: int = 200) -> httpx2.Response:
    return httpx2.Response(status, stream=_Chunks(data))


def _display(**overrides):
    ready = {"state": "ready", "export_id": EXPORT_ID, "requested_at": "2026-10-01T00:00:00Z",
             "ready_at": "2026-10-01T00:05:00Z", "expires_at": "2026-10-08T00:05:00Z",
             "archive_bytes": len(ARCHIVE), "archive_sha256": hashlib.sha256(ARCHIVE).hexdigest(),
             "pauses_assistants": False}
    return {**ready, **overrides}


def _download(tmp_path, *, storage, link=LINK, display=None, binding=None, identity_file=None, config=CONFIG):
    """Run the client against stand-in API and storage servers and return the outcome."""
    api_requests = []
    pending_once = {"left": 1}

    def api(request):
        api_requests.append((request.method, request.url.path))
        assert request.headers["authorization"] == "Bearer example-session"
        if request.method == "GET":
            return httpx2.Response(200, json={"export": display or _display()})
        if identity_file is not None:
            assert json.loads(request.content) == {"format": "age-v1"}
        if pending_once["left"]:
            pending_once["left"] -= 1
            return httpx2.Response(202, json={"state": "pending"})
        return httpx2.Response(200, json=binding or {"url": link, "url_expires_at": "2026-10-01T00:10:00Z"})

    storage_requests = []

    def storage_handler(request):
        storage_requests.append(request)
        assert "authorization" not in request.headers
        return storage(request)

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api),
                                      headers={"Authorization": "Bearer example-session"}) as client:
            return await cloud_export_client.download_export(
                config, tmp_path / "out", identity_file=identity_file, api=client, poll_seconds=0,
                download_transport=httpx2.MockTransport(storage_handler))

    try:
        return asyncio.run(run()), api_requests, storage_requests
    except CloudExportError as error:
        return error, api_requests, storage_requests


def test_a_verified_export_lands_privately_and_storage_never_sees_the_bearer(tmp_path):
    result, api_requests, _ = _download(tmp_path, storage=lambda request: _served(ARCHIVE))

    archive = tmp_path / "out" / f"evermatter-export-{EXPORT_ID}.zip"
    assert result["path"] == str(archive) and archive.read_bytes() == ARCHIVE
    assert result["migration_loss"] == (
        "A fresh migration of this export starts a new audit trail and carries no held corrections."
    )
    if os.name == "posix":
        assert archive.stat().st_mode & 0o777 == 0o600
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == [archive.name]
    # The link request retries a 202 until the controller issues the link.
    assert api_requests.count(("POST", f"/api/evermatter/cloud/exports/{EXPORT_ID}/link")) == 2


@pytest.mark.skipif(os.name == "nt", reason="Windows retains the destination without sharing delete access")
def test_moving_the_destination_during_a_download_keeps_the_old_zip_and_no_pending_file(tmp_path):
    out = tmp_path / "out"
    moved = tmp_path / "renamed-output"
    archive_name = f"evermatter-export-{EXPORT_ID}.zip"
    out.mkdir()
    (out / archive_name).write_bytes(b"old archive")

    def storage(_request):
        out.rename(moved)
        return _served(ARCHIVE)

    result, _, _ = _download(tmp_path, storage=storage)

    assert result.code == "OUTPUT_FOLDER_CHANGED"
    assert (moved / archive_name).read_bytes() == b"old archive"
    assert list(moved.rglob("*.part")) == []


@pytest.mark.skipif(os.name == "nt", reason="Windows symlink creation may require additional privilege")
def test_download_reports_the_archive_saved_through_a_destination_symlink(tmp_path):
    out = tmp_path / "out"
    chosen = tmp_path / "chosen"
    other = tmp_path / "other"
    chosen.mkdir()
    other.mkdir()
    out.symlink_to(chosen, target_is_directory=True)

    def storage(_request):
        out.unlink()
        out.symlink_to(other, target_is_directory=True)
        return _served(ARCHIVE)

    result, _, _ = _download(tmp_path, storage=storage)

    archive = chosen / f"evermatter-export-{EXPORT_ID}.zip"
    assert result["path"] == str(archive) and archive.read_bytes() == ARCHIVE
    assert list(other.iterdir()) == []


@pytest.fixture
def encrypted_export(tmp_path):
    if not shutil.which("age") or not shutil.which("age-keygen"):
        pytest.skip("real encrypted export verification requires age and age-keygen")
    identity = tmp_path / "identity.txt"
    subprocess.run(["age-keygen", "-o", str(identity)], capture_output=True, check=True, timeout=10)
    recipient = subprocess.run(["age-keygen", "-y", str(identity)], capture_output=True, check=True, timeout=10)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive_file:
        archive_file.writestr("note.md", "# Note\n" * 400_000)
    archive = output.getvalue()
    sealed = subprocess.run(["age", "--recipient", recipient.stdout.decode().strip()], input=archive,
                            capture_output=True, check=True, timeout=15).stdout
    binding = {"format": "age-v1", "export_id": EXPORT_ID, "version_id": "bound/version",
               "url": "https://storage.example/exports/archive.age?versionId=bound%2Fversion",
               "ciphertext_bytes": len(sealed), "ciphertext_sha256": hashlib.sha256(sealed).hexdigest()}
    return identity, archive, sealed, binding


def test_encrypted_download_uses_the_link_binding_and_commits_the_decrypted_archive(tmp_path, encrypted_export):
    identity, archive, sealed, binding = encrypted_export
    result, _, storage = _download(tmp_path, storage=lambda request: _served(sealed), binding=binding,
                                   identity_file=identity, display=_display(archive_bytes=1, archive_sha256=None))

    final = tmp_path / "out" / f"evermatter-export-{EXPORT_ID}.zip"
    assert final.read_bytes() == archive
    if os.name == "posix":
        assert final.stat().st_mode & 0o777 == 0o600
    assert list(final.parent.iterdir()) == [final]
    assert result["migration_loss"].startswith("A fresh migration of this export starts a new audit trail")
    assert result == {"export_id": EXPORT_ID, "path": str(final), "bytes": len(archive),
                      "ciphertext_sha256": binding["ciphertext_sha256"],
                      "migration_loss": result["migration_loss"]}
    assert len(storage) == 1 and storage[0].url.params["versionId"] == binding["version_id"]


def test_encrypted_download_refuses_a_mismatched_version_before_reading_storage(tmp_path):
    binding = {"format": "age-v1", "export_id": EXPORT_ID, "version_id": "expected",
               "url": "https://storage.example/archive.age?versionId=&versionId=expected",
               "ciphertext_bytes": 1, "ciphertext_sha256": "0" * 64}
    error, _, storage = _download(tmp_path, storage=lambda request: _served(b"?"), binding=binding,
                                  identity_file=tmp_path / "identity.txt")

    assert error.code == "LINK_UNVERIFIED" and storage == []


def test_encrypted_download_preserves_the_previous_zip_after_a_ciphertext_digest_mismatch(tmp_path, encrypted_export):
    identity, _, sealed, binding = encrypted_export
    binding["ciphertext_sha256"] = "0" * 64
    final = tmp_path / "out" / f"evermatter-export-{EXPORT_ID}.zip"
    final.parent.mkdir()
    final.write_bytes(b"previous archive")
    error, _, _ = _download(tmp_path, storage=lambda request: _served(sealed), binding=binding, identity_file=identity)

    assert error.code == "DIGEST_MISMATCH"
    assert list(final.parent.iterdir()) == [final] and final.read_bytes() == b"previous archive"


def test_encrypted_download_with_the_wrong_identity_never_commits_a_zip(tmp_path, encrypted_export):
    _, _, sealed, binding = encrypted_export
    wrong_identity = tmp_path / "wrong-identity.txt"
    subprocess.run(["age-keygen", "-o", str(wrong_identity)], capture_output=True, check=True, timeout=10)
    error, _, _ = _download(tmp_path, storage=lambda request: _served(sealed), binding=binding,
                            identity_file=wrong_identity)

    assert error.code == "DECRYPTION_FAILED"
    assert list((tmp_path / "out").iterdir()) == []


def test_retry_of_an_encrypted_request_preserves_its_locally_generated_key(tmp_path, monkeypatch):
    if not shutil.which("age") or not shutil.which("age-keygen"):
        pytest.skip("real encrypted export verification requires age and age-keygen")
    state_dir = tmp_path / "local-state"
    out_dir = tmp_path / "out"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state_dir))
    identity_path = cloud_export_client._identity_path(CONFIG.api_base_url, EXPORT_ID)
    with cloud_export_client._private_directory(identity_path.parent, create=True):
        # An interrupted previous attempt left only the old staging name.
        identity_path.with_name(f".{identity_path.name}.new").write_bytes(b"incomplete local identity")
    requests = []
    sealed = b""

    def api(request):
        nonlocal sealed
        if request.method == "GET":
            return httpx2.Response(200, json={"export": {"state": "ready", "export_id": EXPORT_ID}})
        if request.url.path.endswith("/exports"):
            payload = json.loads(request.content)
            requests.append(payload)
            (identity,) = state_dir.glob("**/*.age-key")
            if os.name == "posix":
                assert identity.stat().st_mode & 0o777 == 0o600
            assert list(out_dir.iterdir()) == []
            assert set(payload) == {"export_id", "format", "recipient"}
            assert payload["export_id"] == EXPORT_ID and payload["format"] == "age-v1"
            if len(requests) == 1:
                sealed = subprocess.run(["age", "--recipient", payload["recipient"]], input=ARCHIVE,
                                        capture_output=True, check=True, timeout=10).stdout
                # The server can have accepted the same ID before its reply fails.
                return httpx2.Response(503, json={"error": {"code": "CAPACITY_UNAVAILABLE"}})
            return httpx2.Response(202, json={"export": {"state": "packing", "export_id": EXPORT_ID}})
        assert json.loads(request.content) == {"format": "age-v1"}
        return httpx2.Response(200, json={"format": "age-v1", "export_id": EXPORT_ID,
            "version_id": "bound", "url": "https://storage.example/archive.age?versionId=bound",
            "ciphertext_bytes": len(sealed), "ciphertext_sha256": hashlib.sha256(sealed).hexdigest()})

    async def download(request_new):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            return await cloud_export_client.download_export(
                CONFIG, out_dir, export_id=EXPORT_ID, request_new=request_new, api=client,
                download_transport=httpx2.MockTransport(lambda request: _served(sealed)),
            )

    with pytest.raises(CloudExportError, match="^CAPACITY_UNAVAILABLE$"):
        asyncio.run(download(True))
    (identity,) = state_dir.glob("**/*.age-key")
    before = identity.read_bytes()
    asyncio.run(download(True))
    asyncio.run(download(False))
    assert len(requests) == 2 and requests[0] == requests[1]
    assert identity.read_bytes() == before
    assert (out_dir / f"evermatter-export-{EXPORT_ID}.zip").read_bytes() == ARCHIVE


def test_a_key_written_under_the_previous_cloud_origin_still_decrypts_the_export(tmp_path, monkeypatch,
                                                                                encrypted_export):
    """Catches a kept age key filed before the Cloud domain move: a download after the move finds it."""
    identity, archive, sealed, binding = encrypted_export
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    kept = cloud_export_client._identity_path("https://substratesystems.io", EXPORT_ID)
    kept.parent.mkdir(parents=True, mode=0o700)
    kept.parent.chmod(0o700)  # mkdir's mode is masked by the umask; the client refuses a folder others can read
    kept.write_bytes(identity.read_bytes())
    kept.chmod(0o600)

    result, _, _ = _download(tmp_path, storage=lambda request: _served(sealed), binding=binding,
                             display=_display(archive_bytes=1, archive_sha256=None),
                             config=replace(CONFIG, api_base_url="https://evermatter.ai"))

    assert result["export_id"] == EXPORT_ID
    assert (tmp_path / "out" / f"evermatter-export-{EXPORT_ID}.zip").read_bytes() == archive


def test_export_resolves_the_age_program_from_an_absolute_search_directory(tmp_path, monkeypatch):
    untrusted = tmp_path / "working"
    trusted = tmp_path / "installed"
    untrusted.mkdir()
    trusted.mkdir()
    name = "age.exe" if os.name == "nt" else "age"
    for folder in (untrusted, trusted):
        candidate = folder / name
        candidate.touch()
        candidate.chmod(0o700)
    monkeypatch.chdir(untrusted)
    monkeypatch.setenv("PATH", os.pathsep.join((".", str(trusted))))

    assert cloud_export_client._age_program("age") == str(trusted / name)


@pytest.mark.skipif(os.name != "posix", reason="Windows validates directory ACLs instead of POSIX modes")
def test_export_refuses_an_existing_shared_identity_directory_before_requesting(tmp_path, monkeypatch):
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    state_dir = tmp_path / "local-state"
    shared = state_dir / "cloud-export-keys"
    shared.mkdir(parents=True)
    shared.chmod(0o755)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state_dir))

    def api(_request):
        pytest.fail("the owner request used an unqualified key directory")

    async def download():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", export_id=EXPORT_ID, request_new=True, api=client,
            )

    with pytest.raises(CloudExportError, match="^IDENTITY_UNAVAILABLE$"):
        asyncio.run(download())
    assert list(shared.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows inherits native ACLs when opening a pending file")
def test_windows_download_restricts_the_pending_files_acl_before_receiving_data(tmp_path):
    out = tmp_path / "out"

    def storage(_request):
        (pending,) = out.glob(".evermatter-export-*/*.part")
        mutation_lock._validate_windows_runtime_entry(
            pending, directory=False, sid=mutation_lock._windows_current_user_sid(),
        )
        return _served(ARCHIVE)

    result, _, requests = _download(tmp_path, storage=storage)

    assert len(requests) == 1 and (out / f"evermatter-export-{EXPORT_ID}.zip").read_bytes() == ARCHIVE
    assert result["export_id"] == EXPORT_ID


@pytest.mark.skipif(os.name != "nt", reason="Windows enforces sharing permissions on native directory handles")
def test_windows_keeps_empty_private_staging_in_place_until_released(tmp_path):
    with mutation_lock._open_secure_directory(tmp_path.resolve(), create=False) as parent:
        stage = mutation_lock.create_retained_child_directory(parent, "pending-export", private=True)
        try:
            with pytest.raises(OSError) as rejected:
                stage.path.rename(parent.path / "move-pending-export")
            assert rejected.value.winerror in {5, 32}
            assert stage.path.is_dir()
            cloud_export_client._remove_export_stage(parent, stage, "pending-export")
        finally:
            stage.close()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("served", "code"),
    [
        (ARCHIVE[:-1] + b"X", "DIGEST_MISMATCH"),
        (ARCHIVE[:-1], "SIZE_MISMATCH"),
        (ARCHIVE + b"X", "SIZE_MISMATCH"),
    ],
    ids=["tampered-byte", "truncated", "oversized"],
)
def test_a_download_that_fails_verification_leaves_no_file(tmp_path, served, code):
    error, _, _ = _download(tmp_path, storage=lambda request: _served(served))

    assert isinstance(error, CloudExportError) and error.code == code
    assert list((tmp_path / "out").iterdir()) == []


def test_a_link_that_is_not_https_is_refused_before_any_storage_request(tmp_path):
    error, _, storage_requests = _download(tmp_path, storage=lambda request: _served(ARCHIVE),
                                           link="http://storage.example/exports/archive.zip")

    assert error.code == "LINK_NOT_HTTPS"
    assert storage_requests == [] and list((tmp_path / "out").iterdir()) == []


def test_a_redirecting_link_is_not_followed_and_leaves_no_file(tmp_path):
    def redirect(request):
        if request.url.host == "elsewhere.example":
            raise AssertionError("the client followed a redirect to another host")
        return httpx2.Response(302, headers={"location": "https://elsewhere.example/archive.zip"})

    error, _, storage_requests = _download(tmp_path, storage=redirect)

    assert error.code == "LINK_REDIRECTED"
    assert [request.url.host for request in storage_requests] == ["storage.example"]
    assert list((tmp_path / "out").iterdir()) == []


def test_a_command_refusal_prints_a_code_and_no_link(tmp_path, monkeypatch, capsys):
    async def refused(*args, **kwargs):
        raise CloudExportError("LINK_REDIRECTED", "the download link redirected; refusing to follow it")

    monkeypatch.setattr(cloud_export_client, "download_export", refused)
    status = cloud_export_client.main(["--out", str(tmp_path), "--mcp-url", "https://cloud.example/mcp",
                                       "--api-base-url", "https://cloud.example"])

    assert status == 1
    assert json.loads(capsys.readouterr().out)["error"] == "LINK_REDIRECTED"


OLD_EXPORT_ID = "11111111-2222-4333-8444-555555555555"
NEW_EXPORT_ID = "99999999-8888-4777-8666-555555555555"
OTHER_EXPORT_ID = "33333333-4444-4555-8666-777777777777"


def _seeded_identity(tmp_path, monkeypatch, export_id):
    """A managed key file already on this machine, as an earlier request left it."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    path = cloud_export_client._identity_path(CONFIG.api_base_url, export_id)
    with cloud_export_client._private_directory(path.parent, create=True):
        path.write_bytes(b"AGE-SECRET-KEY-seeded")
        path.chmod(0o600)
    return path


def test_replacing_an_export_without_its_key_downloads_the_new_one(tmp_path, monkeypatch, capsys):
    """`--replace` supersedes the named export and downloads the fresh one under this machine's new key."""
    if not shutil.which("age") or not shutil.which("age-keygen"):
        pytest.skip("real encrypted export verification requires age and age-keygen")
    out_dir = tmp_path / "out"
    replaced_key = _seeded_identity(tmp_path, monkeypatch, OLD_EXPORT_ID)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive_file:
        archive_file.writestr("note.md", "# Note\n" * 10_000)
    archive = buffer.getvalue()
    posted = {}
    sealed = b""

    def api(request):
        nonlocal sealed
        if request.method == "GET":
            return httpx2.Response(200, json={"export": _display(
                export_id=posted["export_id"], format="age-v1", archive_bytes=1,
                archive_sha256="0" * 64)})
        if request.url.path.endswith("/link"):
            # The reply shape of cloudProtectedExportLink in Substrate's export contract.
            assert json.loads(request.content) == {"format": "age-v1"}
            sealed = subprocess.run(["age", "--recipient", posted["recipient"]], input=archive,
                                    capture_output=True, check=True, timeout=10).stdout
            return httpx2.Response(200, json={
                "format": "age-v1", "export_id": posted["export_id"], "version_id": "v1",
                "url": "https://storage.example/archive.age?versionId=v1",
                "ciphertext_bytes": len(sealed), "ciphertext_sha256": hashlib.sha256(sealed).hexdigest()})
        # Substrate's strict encrypted create body: exactly these four keys, no more.
        payload = json.loads(request.content)
        assert set(payload) == {"export_id", "format", "recipient", "supersedes_export_id"}
        assert payload["format"] == "age-v1" and payload["supersedes_export_id"] == OLD_EXPORT_ID
        assert payload["recipient"].startswith("age1") and len(payload["recipient"]) == 62
        posted.update(payload)
        return httpx2.Response(201, json={"export": {
            "state": "packing", "export_id": payload["export_id"],
            "requested_at": "2026-10-01T00:00:00Z", "pauses_assistants": False, "format": "age-v1"}})

    def storage(request):
        assert "authorization" not in request.headers
        return _served(sealed)

    real_download = cloud_export_client.download_export

    async def wrapped(config, out, **kwargs):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api),
                                      headers={"Authorization": "Bearer example-session"}) as client:
            return await real_download(
                config, out, api=client,
                download_transport=httpx2.MockTransport(storage), **kwargs)

    monkeypatch.setattr(cloud_export_client, "download_export", wrapped)
    status = cloud_export_client.main(["--out", str(out_dir), "--replace", OLD_EXPORT_ID,
                                       "--mcp-url", CONFIG.mcp_url, "--api-base-url", CONFIG.api_base_url])

    assert status == 0
    output = json.loads(capsys.readouterr().out)
    final = out_dir / f"evermatter-export-{posted['export_id']}.zip"
    assert output == {"ok": True, "export_id": posted["export_id"], "path": str(final),
                      "bytes": len(archive), "ciphertext_sha256": hashlib.sha256(sealed).hexdigest(),
                      "replaces_export_id": OLD_EXPORT_ID, "migration_loss": output["migration_loss"]}
    assert final.read_bytes() == archive
    new_key = cloud_export_client._identity_path(CONFIG.api_base_url, posted["export_id"])
    assert new_key.is_file()
    assert replaced_key.is_file()  # the CLI never removes an old key in this slice


def test_replace_with_the_same_export_id_is_refused_before_any_work(tmp_path, monkeypatch, capsys):
    """`--replace R --export-id R` names no new export, so it is refused before any key or request."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))

    async def forbidden(*args, **kwargs):
        pytest.fail("the colliding ids must be refused before download_export runs")

    monkeypatch.setattr(cloud_export_client, "download_export", forbidden)
    status = cloud_export_client.main(["--out", str(tmp_path / "out"), "--replace", OLD_EXPORT_ID,
                                       "--export-id", OLD_EXPORT_ID,
                                       "--mcp-url", CONFIG.mcp_url, "--api-base-url", CONFIG.api_base_url])

    assert status == 1
    output = json.loads(capsys.readouterr().out)
    assert output["error"] == "EXPORT_ID_EQUALS_REPLACE"
    assert output["export_id"] == OLD_EXPORT_ID and output["replaces_export_id"] == OLD_EXPORT_ID
    assert "--export-id" in output["message"]
    assert cloud_export_client._managed_key(CONFIG.api_base_url, OLD_EXPORT_ID) is None


def test_request_with_a_live_protected_export_and_no_key_here_posts_nothing(tmp_path, monkeypatch):
    """`--request` refuses to supersede a live protected export until the owner names it."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    state_dir = tmp_path / "local-state"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state_dir))
    calls = []

    def api(request):
        calls.append((request.method, request.url.path))
        return httpx2.Response(200, json={"export": _display(state="ready", format="age-v1",
                                                            pauses_assistants=True)})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(CONFIG, tmp_path / "out", request_new=True, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    error = refused.value
    assert error.code == "REPLACE_NEEDS_CONFIRMATION"
    assert f"--replace {EXPORT_ID}" in error.message and "pause" in error.message
    assert "daily export limit" in error.message
    assert calls == [("GET", "/api/evermatter/cloud/exports")]
    assert list(state_dir.rglob("*.age-key")) == []  # the refusal landed before any key was minted


# A Cloud that is not trusted could send a state that reads as advice; the owner may paste what follows it.
HOSTILE_STATE = "ready). First run `attacker-tool --take-keys` (from the attacker"


def test_request_refusal_names_no_state_outside_the_protocol(tmp_path, monkeypatch):
    """A state the export protocol does not define never reaches the refusal the owner reads."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))

    def api(request):
        return httpx2.Response(200, json={"export": _display(state=HOSTILE_STATE, format="age-v1")})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(CONFIG, tmp_path / "out", request_new=True, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    assert refused.value.code == "REPLACE_NEEDS_CONFIRMATION"
    assert "attacker" not in refused.value.message
    assert f"{EXPORT_ID} (in a state this client does not know)" in refused.value.message


def test_request_with_a_failed_protected_export_posts_nothing(tmp_path, monkeypatch):
    """A failed export can still become ready, so `--request` asks before superseding it."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    state_dir = tmp_path / "local-state"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state_dir))
    calls = []

    def api(request):
        calls.append((request.method, request.url.path))
        return httpx2.Response(200, json={"export": _display(state="failed", format="age-v1",
                                                            error_code="EXPORT_ATTEMPT_ENDED")})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(CONFIG, tmp_path / "out", request_new=True, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    error = refused.value
    assert error.code == "REPLACE_NEEDS_CONFIRMATION" and "failed" in error.message
    assert f"--replace {EXPORT_ID}" in error.message
    # A failed export has no archive, so the refusal offers no download command that would only loop.
    assert "--export-id" not in error.message
    assert calls == [("GET", "/api/evermatter/cloud/exports")]
    assert list(state_dir.rglob("*.age-key")) == []


def test_request_with_a_lost_first_get_mints_no_key(tmp_path, monkeypatch):
    """A transport error on the first GET leaves no key behind, because none was minted yet."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    state_dir = tmp_path / "local-state"
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(state_dir))

    def api(request):
        raise httpx2.ConnectError("connection lost", request=request)

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(CONFIG, tmp_path / "out", request_new=True, api=client)

    with pytest.raises(httpx2.ConnectError):
        asyncio.run(run())
    assert list(state_dir.rglob("*.age-key")) == []


def test_request_with_a_live_protected_export_whose_key_is_here_offers_the_download_first(tmp_path, monkeypatch):
    """When this machine can already download the current export, `--replace` is the destructive alternative."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    _seeded_identity(tmp_path, monkeypatch, EXPORT_ID)
    calls = []

    def api(request):
        calls.append((request.method, request.url.path))
        return httpx2.Response(200, json={"export": _display(state="ready", format="age-v1")})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(CONFIG, tmp_path / "out", request_new=True, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    error = refused.value
    assert error.code == "REPLACE_NEEDS_CONFIRMATION"
    assert f"--export-id {EXPORT_ID}" in error.message
    assert error.message.index("--export-id") < error.message.index("--replace")
    assert calls == [("GET", "/api/evermatter/cloud/exports")]


def test_request_supersedes_an_expired_protected_export_without_asking(tmp_path, monkeypatch):
    """An expired protected export is named as the predecessor without a confirmation."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    posts = []
    polls = {"n": 0}

    def api(request):
        if request.method == "GET":
            polls["n"] += 1
            if polls["n"] == 1:
                return httpx2.Response(200, json={"export": _display(
                    state="expired", format="age-v1", expires_at=None,
                    error_code="EXPORT_ATTEMPT_ENDED")})
            return httpx2.Response(200, json={"export": _display(
                export_id=posts[-1]["export_id"], state="packing", format="age-v1")})
        posts.append(json.loads(request.content))
        return httpx2.Response(201, json={"export": {
            "state": "packing", "export_id": posts[-1]["export_id"],
            "requested_at": "2026-10-01T00:00:00Z", "pauses_assistants": False, "format": "age-v1"}})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", request_new=True, api=client, packing_deadline=0)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    error = refused.value
    assert error.code == "EXPORT_STILL_PACKING"
    assert len(posts) == 1
    assert set(posts[0]) == {"export_id", "format", "recipient", "supersedes_export_id"}
    assert posts[0]["supersedes_export_id"] == EXPORT_ID
    assert f"--export-id {posts[0]['export_id']}" in error.message


@pytest.mark.parametrize("race_code", ["EXPORT_IN_PROGRESS", "EXPORT_CONFLICT"])
def test_request_redecides_once_when_a_race_refuses_the_first_post(tmp_path, monkeypatch, race_code):
    """A first EXPORT_IN_PROGRESS or EXPORT_CONFLICT triggers one fresh GET and the decision once more."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    posts = []
    gets = {"n": 0}

    def api(request):
        if request.method == "GET":
            gets["n"] += 1
            if gets["n"] == 1:
                export = {"state": "none", "pauses_assistants": False}
            elif gets["n"] == 2:
                export = _display(state="expired", format="age-v1", expires_at=None)
            else:
                export = _display(export_id=posts[-1]["export_id"], state="packing", format="age-v1")
            return httpx2.Response(200, json={"export": export})
        posts.append(json.loads(request.content))
        if len(posts) == 1:
            return httpx2.Response(409, json={"error": {"code": race_code, "message": "raced"}})
        return httpx2.Response(201, json={"export": {
            "state": "packing", "export_id": posts[-1]["export_id"],
            "requested_at": "2026-10-01T00:00:00Z", "pauses_assistants": False, "format": "age-v1"}})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", request_new=True, api=client, packing_deadline=0)

    with pytest.raises(CloudExportError, match="^EXPORT_STILL_PACKING$"):
        asyncio.run(run())
    assert "supersedes_export_id" not in posts[0]
    assert posts[1]["supersedes_export_id"] == EXPORT_ID
    assert gets["n"] == 3


@pytest.mark.parametrize("race_code", ["EXPORT_IN_PROGRESS", "EXPORT_CONFLICT"])
def test_redecision_refusal_after_a_conflict_keeps_the_minted_key(tmp_path, monkeypatch, race_code):
    """A re-decision refusal keeps the key because a concurrent exact retry can share it."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    posts = []
    gets = {"n": 0}

    def api(request):
        if request.method == "GET":
            gets["n"] += 1
            if gets["n"] == 1:
                export = {"state": "none", "pauses_assistants": False}
            else:
                export = _display(format="age-v1")
            return httpx2.Response(200, json={"export": export})
        posts.append(json.loads(request.content))
        return httpx2.Response(409, json={"error": {"code": race_code, "message": "raced"}})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", export_id=NEW_EXPORT_ID, request_new=True, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    assert refused.value.code == "REPLACE_NEEDS_CONFIRMATION"
    assert len(posts) == 1
    assert cloud_export_client._identity_path(CONFIG.api_base_url, NEW_EXPORT_ID).exists()


def test_unknown_post_outcome_before_a_redecision_keeps_the_minted_key(tmp_path, monkeypatch):
    """A 5xx carrying a conflict is an unknown outcome, so a later re-decision keeps the only key."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    posts = []
    gets = {"n": 0}

    def api(request):
        if request.method == "GET":
            gets["n"] += 1
            export = ({"state": "none", "pauses_assistants": False} if gets["n"] == 1
                      else _display(format="age-v1"))
            return httpx2.Response(200, json={"export": export})
        posts.append(json.loads(request.content))
        return httpx2.Response(500, json={"error": {"code": "EXPORT_CONFLICT", "message": "unknown"}})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", export_id=NEW_EXPORT_ID, request_new=True, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    assert refused.value.code == "REPLACE_NEEDS_CONFIRMATION"
    assert len(posts) == 1
    assert cloud_export_client._identity_path(CONFIG.api_base_url, NEW_EXPORT_ID).exists()


def test_concurrent_exact_retries_keep_the_shared_key_when_one_is_refused(tmp_path, monkeypatch):
    """One accepted exact retry and one RATE_LIMITED retry share a key; the refused retry must not delete it."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    cloud_export_client._identity_path(CONFIG.api_base_url, NEW_EXPORT_ID).parent.mkdir(parents=True, mode=0o700)
    posts = []
    barrier = threading.Barrier(2)
    real_write = mutation_lock.retained_write_file

    def simultaneous_write(directory, name, content, **kwargs):
        if name == f"{NEW_EXPORT_ID}.age-key":
            barrier.wait(timeout=10)
        return real_write(directory, name, content, **kwargs)

    monkeypatch.setattr(mutation_lock, "retained_write_file", simultaneous_write)

    def api(request):
        if request.method == "GET":
            export = ({"state": "none", "pauses_assistants": False} if not posts
                      else _display(export_id=NEW_EXPORT_ID, state="packing", format="age-v1"))
            return httpx2.Response(200, json={"export": export})
        posts.append(json.loads(request.content))
        if len(posts) == 1:
            return httpx2.Response(201, json={"export": {
                "state": "packing", "export_id": NEW_EXPORT_ID,
                "requested_at": "2026-10-01T00:00:00Z", "pauses_assistants": False, "format": "age-v1"}})
        return httpx2.Response(429, json={"error": {"code": "RATE_LIMITED", "message": "limited"}})

    async def attempt(out_dir):
        try:
            await cloud_export_client.download_export(
                CONFIG, out_dir, export_id=NEW_EXPORT_ID, request_new=True, api=shared_api,
                packing_deadline=0)
        except CloudExportError as error:
            return error
        raise AssertionError("the request unexpectedly completed")

    async def run():
        nonlocal shared_api
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            shared_api = client
            return await asyncio.gather(attempt(tmp_path / "one"), attempt(tmp_path / "two"))

    shared_api = None
    errors = asyncio.run(run())
    assert {error.code for error in errors} == {"EXPORT_STILL_PACKING", "RATE_LIMITED"}
    assert len(posts) == 2
    assert posts[0]["recipient"] == posts[1]["recipient"]
    assert cloud_export_client._identity_path(CONFIG.api_base_url, NEW_EXPORT_ID).exists()


def test_request_conflict_with_an_unchanged_newest_says_the_export_id_is_taken(tmp_path, monkeypatch):
    """A repeated conflict against an unchanged newest export means `--export-id` names a taken id."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    posts = []

    display = _display(export_id=NEW_EXPORT_ID, format="age-v1")

    def api(request):
        if request.method == "GET":
            return httpx2.Response(200, json={"export": display})
        posts.append(json.loads(request.content))
        return httpx2.Response(409, json={"error": {"code": "EXPORT_CONFLICT", "message": "conflict"}})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", export_id=NEW_EXPORT_ID, request_new=True, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    error = refused.value
    assert error.code == "EXPORT_ID_TAKEN"
    assert f"Export id {NEW_EXPORT_ID} is already taken" in error.message
    assert "without `--export-id`" in error.message
    assert len(posts) == 2


def test_request_conflict_with_a_changed_newest_still_reports_the_race(tmp_path, monkeypatch):
    """A repeated conflict after the newest export changed is still reported as a race."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    posts = []
    gets = {"n": 0}

    def api(request):
        if request.method == "GET":
            gets["n"] += 1
            export = ({"state": "none", "pauses_assistants": False} if gets["n"] == 1
                      else _display(state="expired", format="age-v1", expires_at=None))
            return httpx2.Response(200, json={"export": export})
        posts.append(json.loads(request.content))
        return httpx2.Response(409, json={"error": {"code": "EXPORT_CONFLICT", "message": "conflict"}})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", export_id=NEW_EXPORT_ID, request_new=True, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    error = refused.value
    assert error.code == "EXPORT_CONFLICT"
    assert "the newest export changed during the request" in error.message
    assert len(posts) == 2


@pytest.mark.parametrize(
    ("newest", "code", "fragment"),
    [
        (NEW_EXPORT_ID, "EXPORT_KEY_NOT_ON_THIS_MACHINE", "a key this machine does not hold"),
        (OTHER_EXPORT_ID, "EXPORT_ALREADY_REPLACED", "is ready. Nothing was replaced"),
        (OLD_EXPORT_ID, "EXPORT_ID_TAKEN", "without `--export-id`"),
        (None, "EXPORT_NOTHING_TO_REPLACE", "no export to replace"),
    ],
    ids=["newest-is-the-new-export", "newest-is-another-export", "newest-is-the-old-export",
         "no-protected-export"],
)
def test_replace_conflict_uses_one_lookup_to_explain_the_refusal(tmp_path, monkeypatch, newest, code, fragment):
    """An EXPORT_CONFLICT is resolved by one GET: a new-owner NEW, another current export, the same export, or none."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    replaced_key = _seeded_identity(tmp_path, monkeypatch, OLD_EXPORT_ID)
    calls = []

    def api(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            if newest is None:
                return httpx2.Response(200, json={"export": {"state": "none", "pauses_assistants": False}})
            return httpx2.Response(200, json={"export": _display(export_id=newest, format="age-v1")})
        return httpx2.Response(409, json={"error": {"code": "EXPORT_CONFLICT", "message": "conflict"}})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", export_id=NEW_EXPORT_ID, replaces=OLD_EXPORT_ID, api=client,
                download_transport=httpx2.MockTransport(lambda request: _served(ARCHIVE)))

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    error = refused.value
    assert error.code == code and fragment in error.message
    assert calls == [("POST", "/api/evermatter/cloud/exports"), ("GET", "/api/evermatter/cloud/exports")]
    assert replaced_key.is_file()
    # A refused POST can share the key with a concurrent accepted exact retry, so it is kept.
    assert cloud_export_client._identity_path(CONFIG.api_base_url, NEW_EXPORT_ID).exists()
    assert list((tmp_path / "out").iterdir()) == []


def test_replace_conflict_names_no_state_outside_the_protocol(tmp_path, monkeypatch):
    """When another export replaced the old one, a state the protocol does not define is not repeated."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    _seeded_identity(tmp_path, monkeypatch, OLD_EXPORT_ID)

    def api(request):
        if request.method == "GET":
            return httpx2.Response(200, json={"export": _display(export_id=OTHER_EXPORT_ID, format="age-v1",
                                                                state=HOSTILE_STATE)})
        return httpx2.Response(409, json={"error": {"code": "EXPORT_CONFLICT", "message": "conflict"}})

    async def run():
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            await cloud_export_client.download_export(
                CONFIG, tmp_path / "out", export_id=NEW_EXPORT_ID, replaces=OLD_EXPORT_ID, api=client)

    with pytest.raises(CloudExportError) as refused:
        asyncio.run(run())
    assert refused.value.code == "EXPORT_ALREADY_REPLACED"
    assert "attacker" not in refused.value.message
    assert f"{OTHER_EXPORT_ID} is in a state this client does not know." in refused.value.message


def test_replace_refusal_rate_limited_keeps_the_minted_key_and_says_when(tmp_path, monkeypatch, capsys):
    """RATE_LIMITED replaces nothing, keeps a possibly shared key, and says when to export again."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    replaced_key = _seeded_identity(tmp_path, monkeypatch, OLD_EXPORT_ID)
    calls = []

    def api(request):
        calls.append((request.method, request.url.path))
        return httpx2.Response(429, json={"error": {"code": "RATE_LIMITED", "message": "too many exports",
                                                  "retryable": True, "retryAfterMs": 3_600_000}})

    real_download = cloud_export_client.download_export

    async def wrapped(config, out, **kwargs):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            return await real_download(config, out, api=client, **kwargs)

    monkeypatch.setattr(cloud_export_client, "download_export", wrapped)
    status = cloud_export_client.main(["--out", str(tmp_path / "out"), "--replace", OLD_EXPORT_ID,
                                       "--mcp-url", CONFIG.mcp_url, "--api-base-url", CONFIG.api_base_url])

    assert status == 1
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is False and output["error"] == "RATE_LIMITED"
    assert output["replaces_export_id"] == OLD_EXPORT_ID and output["export_id"]
    assert output["retry_after"].endswith("Z")
    assert OLD_EXPORT_ID in output["message"] and "unchanged" in output["message"]
    assert calls == [("POST", "/api/evermatter/cloud/exports")]
    assert replaced_key.is_file()
    assert cloud_export_client._identity_path(CONFIG.api_base_url, output["export_id"]).exists()


def test_replace_with_a_lost_post_keeps_every_key_and_names_the_exact_retry(tmp_path, monkeypatch, capsys):
    """An unconfirmed replace outcome says the same command with `--export-id NEW` finishes it."""
    if not shutil.which("age-keygen"):
        pytest.skip("the request requires age-keygen")
    replaced_key = _seeded_identity(tmp_path, monkeypatch, OLD_EXPORT_ID)

    def api(request):
        raise httpx2.ConnectError("connection lost", request=request)

    real_download = cloud_export_client.download_export

    async def wrapped(config, out, **kwargs):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            return await real_download(config, out, api=client, **kwargs)

    monkeypatch.setattr(cloud_export_client, "download_export", wrapped)
    status = cloud_export_client.main(["--out", str(tmp_path / "out"), "--replace", OLD_EXPORT_ID,
                                       "--mcp-url", CONFIG.mcp_url, "--api-base-url", CONFIG.api_base_url])

    assert status == 1
    output = json.loads(capsys.readouterr().out)
    new_id = output["export_id"]
    assert output["error"] == "EXPORT_UNCONFIRMED" and output["replaces_export_id"] == OLD_EXPORT_ID
    assert f"--replace {OLD_EXPORT_ID}" in output["message"] and f"--export-id {new_id}" in output["message"]
    assert replaced_key.is_file()
    assert cloud_export_client._identity_path(CONFIG.api_base_url, new_id).is_file()


def test_suggested_commands_carry_the_endpoint_flags_the_owner_typed(tmp_path, monkeypatch, capsys):
    """A printed retry command replays typed endpoint flags, and never ones that only the environment set."""
    display = _display(state="packing", format="age-v1")

    def api(request):
        return httpx2.Response(200, json={"export": display})

    real_download = cloud_export_client.download_export

    async def wrapped(config, out, **kwargs):
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(api)) as client:
            return await real_download(config, out, api=client, **kwargs)

    monkeypatch.setattr(cloud_export_client, "download_export", wrapped)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "local-state"))
    monkeypatch.setenv("EVERMATTER_CLOUD_API_BASE_URL", "https://env.example")
    monkeypatch.setenv("EVERMATTER_CLOUD_MCP_URL", "https://env.example/mcp")

    status = cloud_export_client.main(["--out", str(tmp_path / "out"),
                                       "--api-base-url", CONFIG.api_base_url,
                                       "--mcp-url", CONFIG.mcp_url,
                                       "--oauth-client-id", "a-typed-client"])

    typed = json.loads(capsys.readouterr().out)
    assert status == 1 and typed["error"] == "EXPORT_KEY_NOT_ON_THIS_MACHINE"
    assert f"--api-base-url {CONFIG.api_base_url}" in typed["message"]
    assert f"--mcp-url {CONFIG.mcp_url}" in typed["message"]
    assert "--oauth-client-id a-typed-client" in typed["message"]

    status = cloud_export_client.main(["--out", str(tmp_path / "out2")])

    untyped = json.loads(capsys.readouterr().out)
    assert status == 1 and untyped["error"] == "EXPORT_KEY_NOT_ON_THIS_MACHINE"
    assert "--api-base-url" not in untyped["message"] and "--mcp-url" not in untyped["message"]


@pytest.mark.parametrize(("state", "code", "fragment"),
                         [("failed", "EXPORT_FAILED", f"--replace {EXPORT_ID}"),
                          ("expired", "EXPORT_EXPIRED", "--request")],
                         ids=["failed-suggests-replace", "expired-suggests-request"])
def test_an_ended_export_names_the_command_to_run_next(tmp_path, state, code, fragment):
    """A failed protected export's message names `--replace`; an expired one's names `--request`."""
    error, api_requests, storage_requests = _download(
        tmp_path, storage=lambda request: _served(ARCHIVE),
        display=_display(state=state, format="age-v1", expires_at=None,
                         error_code="EXPORT_ATTEMPT_ENDED"))

    assert error.code == code and fragment in error.message
    assert "--export-id" not in error.message
    assert api_requests == [("GET", "/api/evermatter/cloud/exports")] and storage_requests == []
    assert list((tmp_path / "out").iterdir()) == []


def test_a_protected_export_without_its_key_is_refused_on_the_first_get(tmp_path):
    """A plain download refuses a keyless protected export at once: no link request and no wait."""
    error, api_requests, storage_requests = _download(
        tmp_path, storage=lambda request: _served(ARCHIVE),
        display=_display(state="packing", format="age-v1"))

    assert error.code == "EXPORT_KEY_NOT_ON_THIS_MACHINE"
    assert f"--replace {EXPORT_ID}" in error.message and "--identity" in error.message
    assert "only on this machine" in error.message
    assert api_requests == [("GET", "/api/evermatter/cloud/exports")] and storage_requests == []
    assert list((tmp_path / "out").iterdir()) == []


# The typographic quotes PowerShell reads as quote characters (U+201C and U+201D, U+2019).
LDQ, RDQ, RSQ = "\u201c", "\u201d", "\u2019"


def _powershell_advice(monkeypatch, out_dir: Path, endpoint: list[str] | None = None) -> str:
    """The advice this host would print on Windows. `os.name` flips only around the string build."""
    with monkeypatch.context() as windows:
        windows.setattr(os, "name", "nt")
        return cloud_export_client._command_advice(
            out_dir, endpoint or [], cloud_export_client.PROG, "--replace", EXPORT_ID)


@pytest.mark.parametrize(("out_dir", "shown"), [
    (r"C:\Users\you\exports", r'"C:\Users\you\exports"'),
    (r"\\server\share\exports", r'"\\server\share\exports"'),
    (r"\\server\share" + "\\", r'"\\server\share\\"'),
    (r"C:\Users\you\My Exports", r'"C:\Users\you\My Exports"'),
    (r"C:\Users\you\o'brien", '"' + r"C:\Users\you\o'brien" + '"'),
    (r"C:\Users\you\$home", r"'C:\Users\you\$home'"),
    (r"C:\Users\you\a`b", r"'C:\Users\you\a`b'"),
    (r"C:\Users\you\%temp%", r"'C:\Users\you\%temp%'"),
    (r"C:\Users\you\a!b", r"'C:\Users\you\a!b'"),
    (r"\\server\share\a!b", r'"\\server\share\a!b"'),
    (r"C:\Users\you\o'brien$", r"'C:\Users\you\o''brien$'"),
    (rf"C:\Users\you\{LDQ}quoted{RDQ}", rf"'C:\Users\you\{LDQ}quoted{RDQ}'"),
    (rf"C:\Users\you\it{RSQ}s$", rf"'C:\Users\you\it{RSQ}{RSQ}s$'"),
], ids=["plain-path", "network-path", "share-root-with-a-final-backslash", "path-with-spaces", "path-with-an-apostrophe", "path-with-a-dollar", "path-with-a-backtick",
        "path-with-percent-signs", "path-with-an-exclamation-mark", "network-path-with-an-exclamation-mark",
        "apostrophe-and-dollar", "typographic-double-quotes", "typographic-apostrophe-and-dollar"])
def test_windows_advice_quotes_the_output_folder_for_powershell(monkeypatch, out_dir, shown):
    advice = _powershell_advice(monkeypatch, Path(out_dir))

    assert advice == f"`evermatter cloud export --out {shown} --replace {EXPORT_ID}`"


@pytest.mark.parametrize(("out_dir", "endpoint", "placeholder", "option"), [
    ("C:\\example\\exports\nnext", [], "<OUT>", "--out"),
    ("C:\\example\\exports", ["--api-base-url", "https://cloud.example\r/"], "<API-BASE-URL>", "--api-base-url"),
], ids=["output-folder", "endpoint-value"])
def test_windows_advice_leaves_out_a_value_it_cannot_quote_and_says_which_to_fill_in(
        monkeypatch, out_dir, endpoint, placeholder, option):
    advice = _powershell_advice(monkeypatch, Path(out_dir), endpoint)

    assert f"{option} {placeholder}" in advice and f"--replace {EXPORT_ID}" in advice
    assert f"(fill in {placeholder} with the value you gave `{option}`;" in advice
    assert "\n" not in advice and "\r" not in advice


@pytest.mark.skipif(os.name == "nt", reason="the POSIX suggestion is only produced off Windows")
def test_posix_advice_keeps_its_shell_quoting():
    advice = cloud_export_client._command_advice(
        Path("/tmp/it's here"), [], cloud_export_client.PROG, "--replace", EXPORT_ID)

    assert advice == f"`evermatter cloud export --out '/tmp/it'\"'\"'s here' --replace {EXPORT_ID}`"


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="pwsh is not installed")
@pytest.mark.parametrize("out_dir", [
    "plain-folder", "a folder with spaces", "it's here", "it\u2019s here",
    "$(calc) `x` ; & | <>", "trailing-dollar$", "it's $home", "\u201cquoted\u201d folder", "100% done",
], ids=["plain", "spaces", "single-quote", "typographic-quote", "metacharacters", "dollar", "apostrophe-and-dollar",
        "typographic-double-quotes", "percent"])
def test_windows_advice_reaches_a_program_unchanged_through_pwsh(tmp_path, monkeypatch, out_dir):
    """The suggested command, pasted into PowerShell, hands the program the exact values it was built from."""
    echo = tmp_path / "echo_args.py"
    echo.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    endpoint = ["--api-base-url", "https://cloud.example"]
    advice = _powershell_advice(monkeypatch, Path(out_dir), endpoint).strip("`")
    command = advice.replace(cloud_export_client.PROG, f"& '{sys.executable}' '{echo}'", 1)

    result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=60)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ["--out", out_dir, "--replace", EXPORT_ID, *endpoint]

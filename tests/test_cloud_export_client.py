"""`exomem cloud export` keeps an archive only when it verifies, and never sends the bearer to storage."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import shutil
import subprocess
import zipfile
from dataclasses import replace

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

    archive = tmp_path / "out" / f"exomem-export-{EXPORT_ID}.zip"
    assert result["path"] == str(archive) and archive.read_bytes() == ARCHIVE
    if os.name == "posix":
        assert archive.stat().st_mode & 0o777 == 0o600
    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == [archive.name]
    # The link request retries a 202 until the controller issues the link.
    assert api_requests.count(("POST", f"/api/evermatter/cloud/exports/{EXPORT_ID}/link")) == 2


@pytest.mark.skipif(os.name == "nt", reason="Windows retains the destination without sharing delete access")
def test_moving_the_destination_during_a_download_keeps_the_old_zip_and_no_pending_file(tmp_path):
    out = tmp_path / "out"
    moved = tmp_path / "renamed-output"
    archive_name = f"exomem-export-{EXPORT_ID}.zip"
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

    archive = chosen / f"exomem-export-{EXPORT_ID}.zip"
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

    final = tmp_path / "out" / f"exomem-export-{EXPORT_ID}.zip"
    assert final.read_bytes() == archive
    if os.name == "posix":
        assert final.stat().st_mode & 0o777 == 0o600
    assert list(final.parent.iterdir()) == [final]
    assert result == {"export_id": EXPORT_ID, "path": str(final), "bytes": len(archive),
                      "ciphertext_sha256": binding["ciphertext_sha256"]}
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
    final = tmp_path / "out" / f"exomem-export-{EXPORT_ID}.zip"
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
    assert (out_dir / f"exomem-export-{EXPORT_ID}.zip").read_bytes() == ARCHIVE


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
    assert (tmp_path / "out" / f"exomem-export-{EXPORT_ID}.zip").read_bytes() == archive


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
        (pending,) = out.glob(".exomem-export-*/*.part")
        mutation_lock._validate_windows_runtime_entry(
            pending, directory=False, sid=mutation_lock._windows_current_user_sid(),
        )
        return _served(ARCHIVE)

    result, _, requests = _download(tmp_path, storage=storage)

    assert len(requests) == 1 and (out / f"exomem-export-{EXPORT_ID}.zip").read_bytes() == ARCHIVE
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

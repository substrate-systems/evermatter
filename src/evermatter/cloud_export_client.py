"""Download the owner's Cloud export over OAuth: a verified archive, or no file."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import stat
import string
import subprocess
import time
import uuid
from contextlib import ExitStack, aclosing, contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2

from . import cloud_address, mutation_lock, state_paths
from .cloud_import_client import (
    CloudImportClientConfig,
    add_endpoint_arguments,
    authorized_api_client,
    server_code,
)

PACKING_DEADLINE_SECONDS = 3600
LINK_DEADLINE_SECONDS = 120
POLL_SECONDS = 5.0
CHUNK_BYTES = 1 << 20
TRANSFER_IDLE_SECONDS = 120
PROTECTED_FORMAT = "age-v1"
KEY_COMMAND_TIMEOUT_SECONDS = 10


class CloudExportError(Exception):
    """A refusal whose code and message are safe to print: neither can carry the download link."""

    def __init__(self, code: str, message: str):
        super().__init__(code)
        self.code = code
        self.message = message


async def _api_json(api: httpx2.AsyncClient, method: str, url: str, *, payload: dict | None = None) -> tuple[int, dict]:
    response = await api.request(method, url, json=payload)
    if response.status_code == 404 and method == "GET":
        raise CloudExportError("EXPORTS_NOT_OFFERED", "this Cloud deployment does not offer exports yet")
    if response.is_error:
        raise CloudExportError(server_code(response), "the Cloud API refused the request")
    return response.status_code, response.json()


async def _wait_until_ready(api: httpx2.AsyncClient, url: str, wanted: str | None, poll_seconds: float,
                            deadline_seconds: float) -> dict:
    deadline = time.monotonic() + deadline_seconds
    while True:
        _, body = await _api_json(api, "GET", url)
        display = body["export"]
        state = display["state"]
        if state == "none":
            raise CloudExportError("EXPORT_NOT_FOUND", "no export exists; request one from your assistant or Home")
        if wanted is not None and display["export_id"].lower() != wanted:
            raise CloudExportError("EXPORT_ID_MISMATCH", "the newest export is a different one; it replaced the requested export")
        # The Cloud export protocol fixes these states.
        if state == "expired":
            raise CloudExportError("EXPORT_EXPIRED", "the export expired; request a new one")
        if state == "failed":
            raise CloudExportError("EXPORT_FAILED", "the export failed; request a new one")
        if state == "ready":
            return display
        if time.monotonic() >= deadline:
            raise CloudExportError("EXPORT_STILL_PACKING", "the export is still packing; run this command again later")
        await asyncio.sleep(poll_seconds)


async def _issue_link(api: httpx2.AsyncClient, url: str, poll_seconds: float, deadline_seconds: float,
                      *, protected: bool) -> dict:
    deadline = time.monotonic() + deadline_seconds
    while True:
        status, body = await _api_json(api, "POST", url, payload={"format": PROTECTED_FORMAT} if protected else None)
        if status == 200:
            return body
        if time.monotonic() >= deadline:
            raise CloudExportError("LINK_PENDING", "the download link was not issued in time; run this command again")
        await asyncio.sleep(poll_seconds)


def _protected_link(body: dict, export_id: str) -> tuple[str, int, str]:
    """Use only the authenticated link response for encrypted archive verification."""
    url, version = body.get("url"), body.get("version_id")
    size, digest = body.get("ciphertext_bytes"), body.get("ciphertext_sha256")
    if (body.get("format") != PROTECTED_FORMAT or body.get("export_id") != export_id
            or not isinstance(url, str) or not isinstance(version, str) or not version
            or type(size) is not int or size <= 0 or not isinstance(digest, str)
            or len(digest) != 64 or not all(char in string.hexdigits for char in digest)):
        raise CloudExportError("LINK_UNVERIFIED", "the encrypted link has no verified export binding")
    if parse_qs(urlsplit(url).query, keep_blank_values=True).get("versionId") != [version]:
        raise CloudExportError("LINK_UNVERIFIED", "the encrypted link does not name the verified storage version")
    return url, size, digest.lower()


def _identity_path(api_base: str, export_id: str) -> Path:
    endpoint = hashlib.sha256(cloud_address.stored_api_origin(api_base).encode()).hexdigest()
    return state_paths.state_store_root() / "cloud-export-keys" / f"{endpoint}-{export_id}.age-key"


def _age_program(name: str) -> str:
    # Windows searches the current directory for a bare executable name. Exclude relative PATH entries too.
    executable = name + ".exe" if os.name == "nt" else name
    for entry in os.get_exec_path():
        candidate = Path(entry) / executable
        if candidate.is_absolute() and candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise CloudExportError("AGE_UNAVAILABLE", "install age and age-keygen in an absolute directory on PATH")


@contextmanager
def _private_directory(path: Path, *, create: bool):
    if os.name == "nt" and create:
        mutation_lock.prepare_windows_private_state_root(path)
    with mutation_lock._open_secure_directory(path, create=create) as directory:
        if os.name == "nt":
            mutation_lock._validate_windows_runtime_entry(
                path, directory=True, sid=mutation_lock._windows_current_user_sid(),
                handle=directory.windows_handle,
            )
        else:
            info = os.fstat(directory.fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise OSError("private export directory permits access by another user")
        yield directory


@contextmanager
def _hold_identity(directory, identity: Path):
    descriptor = mutation_lock._open_secure_file_at(directory, identity.name, os.O_RDONLY)
    try:
        info = os.fstat(descriptor)
        if os.name == "nt":
            import msvcrt

            mutation_lock._validate_windows_runtime_entry(
                identity, directory=False, sid=mutation_lock._windows_current_user_sid(),
                handle=msvcrt.get_osfhandle(descriptor),
            )
        elif info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise OSError("export identity permits access by another user")
        yield descriptor
    finally:
        os.close(descriptor)


def _read_identity(directory, identity: Path) -> bytes:
    with _hold_identity(directory, identity) as descriptor:
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            key = stream.read(4097)
    if len(key) > 4096:
        raise OSError("export identity exceeds the native key file bound")
    return key


def _request_recipient(identity: Path) -> str:
    """Keep the same local key if the owner retries a request whose outcome is unknown."""
    keygen = _age_program("age-keygen")
    try:
        with _private_directory(identity.parent, create=True) as directory:
            try:
                key = _read_identity(directory, identity)
            except FileNotFoundError:
                generated = subprocess.run([keygen], check=True, capture_output=True,
                                           timeout=KEY_COMMAND_TIMEOUT_SECONDS).stdout
                try:
                    mutation_lock.retained_write_file(directory, identity.name, generated, unique_staging=True)
                except FileExistsError:
                    # A concurrent request may have already published the identity.
                    pass
                key = _read_identity(directory, identity)
            result = subprocess.run([keygen, "-y"], input=key, check=True, capture_output=True,
                                    timeout=KEY_COMMAND_TIMEOUT_SECONDS)
            recipient = result.stdout.decode("ascii").strip()
    except (OSError, UnicodeDecodeError, subprocess.SubprocessError, mutation_lock.WindowsRuntimeDaclError):
        raise CloudExportError("IDENTITY_UNAVAILABLE", "the local export identity could not be prepared") from None
    # A native X25519 recipient has the age HRP and exactly 32 encoded key bytes.
    if not recipient.startswith("age1") or len(recipient) != 62:
        raise CloudExportError("IDENTITY_UNAVAILABLE", "the local export identity must use an age X25519 key")
    return recipient


async def _verified_chunks(link: str, size: int | None, sha256: str, transport):
    parts = urlsplit(link)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise CloudExportError("LINK_NOT_HTTPS", "the download link is not a plain https URL")
    digest, written = hashlib.sha256(), 0
    # No auth and no redirects: the OAuth bearer never reaches storage, and a redirect
    # could carry the archive request to a host the link did not name.
    async with httpx2.AsyncClient(transport=transport, follow_redirects=False,
                                  timeout=httpx2.Timeout(30, read=TRANSFER_IDLE_SECONDS)) as storage:
        async with storage.stream("GET", link) as response:
            if response.is_redirect:
                raise CloudExportError("LINK_REDIRECTED", "the download link redirected; refusing to follow it")
            if response.status_code != 200:
                raise CloudExportError("DOWNLOAD_REFUSED", "the storage service refused the download")
            declared = response.headers.get("content-length")
            if size is not None and declared is not None and declared != str(size):
                raise CloudExportError("SIZE_MISMATCH", "the download size differs from the export record")
            # Raw bytes, so the digest covers exactly what storage sent.
            async for chunk in response.aiter_raw(CHUNK_BYTES):
                written += len(chunk)
                if size is not None and written > size:
                    raise CloudExportError("SIZE_MISMATCH", "the download is larger than the export record")
                digest.update(chunk)
                yield chunk
    if size is not None and written != size:
        raise CloudExportError("SIZE_MISMATCH", "the download is smaller than the export record")
    if digest.hexdigest() != sha256:
        raise CloudExportError("DIGEST_MISMATCH", "the download does not match the export's recorded digest")


async def _decrypt_chunks(chunks, identity_file: Path, output, *, managed: bool) -> None:
    """Keep the identity local and stream decrypted bytes to the private pending file."""
    with ExitStack() as held:
        try:
            identity_file = identity_file.absolute()
            if managed:
                directory = held.enter_context(_private_directory(identity_file.parent, create=False))
            else:
                directory = held.enter_context(mutation_lock._open_secure_directory(identity_file.parent.resolve(), create=False))
            descriptor = held.enter_context(_hold_identity(directory, identity_file))
        except (OSError, mutation_lock.WindowsRuntimeDaclError):
            raise CloudExportError("IDENTITY_UNAVAILABLE", "the export requires a private local identity file") from None
        # Windows keeps the name stable with the retained non-delete-sharing handles.
        # On POSIX, age opens the inherited descriptor directly rather than reopening the key by pathname.
        identity = str(directory.path / identity_file.name) if os.name == "nt" else f"/dev/fd/{descriptor}"
        await _run_age(chunks, identity, output, pass_fds=() if os.name == "nt" else (descriptor,))


async def _run_age(chunks, identity: str, output, *, pass_fds: tuple[int, ...]) -> None:
    try:
        process = await asyncio.create_subprocess_exec(
            _age_program("age"), "--decrypt", "--identity", identity, stdin=asyncio.subprocess.PIPE,
            stdout=output, stderr=asyncio.subprocess.DEVNULL, pass_fds=pass_fds,
        )
    except FileNotFoundError:
        raise CloudExportError("AGE_UNAVAILABLE", "install age to download an encrypted export") from None
    assert process.stdin is not None
    try:
        async for chunk in chunks:
            process.stdin.write(chunk)
            await asyncio.wait_for(process.stdin.drain(), TRANSFER_IDLE_SECONDS)
        process.stdin.close()
        if await asyncio.wait_for(process.wait(), TRANSFER_IDLE_SECONDS) != 0:
            raise CloudExportError("DECRYPTION_FAILED", "the encrypted export could not be opened with this identity")
    except (BrokenPipeError, ConnectionResetError) as error:
        raise CloudExportError("DECRYPTION_FAILED", "the encrypted export could not be opened with this identity") from error
    except TimeoutError as error:
        raise CloudExportError("DECRYPTION_TIMED_OUT", "the encrypted export could not be decrypted in time") from error
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


async def _download(link: str, out_dir: Path, final: Path, size: int | None, sha256: str, transport,
                    identity_file: Path | None = None, *, managed_identity: bool = False) -> int:
    if identity_file is not None and identity_file.resolve() == final.resolve():
        raise CloudExportError("IDENTITY_OUTPUT_COLLISION", "choose an output folder that does not contain the identity file")
    # Create the private directory before writing plaintext, including on Windows with inherited destination ACLs.
    name = f".exomem-export-{uuid.uuid4().hex}"
    try:
        with mutation_lock._open_secure_directory(out_dir, create=False) as destination:
            stage = mutation_lock.create_retained_child_directory(destination, name, private=True)
            try:
                return await _verify_then_publish(
                    link, final.name, size, sha256, transport, destination, stage, identity_file, managed_identity,
                )
            finally:
                try:
                    _remove_export_stage(destination, stage, name)
                except OSError:
                    pass
                finally:
                    stage.close()
    except mutation_lock.WindowsRuntimeDaclError:
        raise CloudExportError("PRIVATE_OUTPUT_UNAVAILABLE", "choose a folder that supports private staging files") from None


def _remove_export_stage(destination: mutation_lock._SecureDirectory, stage: mutation_lock._SecureDirectory,
                         name: str) -> None:
    if os.name == "nt":
        # All data files are closed. Open the same empty directory with delete access.
        identity = mutation_lock._windows_handle_identity(stage.windows_handle)
        stage.close()
        deletable = mutation_lock.retain_child_directory(destination, name, delete_access=True)
        try:
            if mutation_lock._windows_handle_identity(deletable.windows_handle) == identity:
                mutation_lock.remove_retained_child_directory(destination, deletable, name)
        finally:
            deletable.close()
    elif mutation_lock._same_directory_path(stage):
        mutation_lock.remove_retained_child_directory(destination, stage, name)


async def _verify_then_publish(link: str, filename: str, size: int | None, sha256: str, transport,
                               destination: mutation_lock._SecureDirectory, stage: mutation_lock._SecureDirectory,
                               identity_file: Path | None, managed_identity: bool) -> int:
    pending = "archive.part"
    descriptor = mutation_lock._open_secure_file_at(
        stage, pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, delete_access=os.name == "nt",
    )
    with os.fdopen(descriptor, "wb") as output:
        try:
            if os.name == "nt":
                import msvcrt

                mutation_lock._validate_windows_runtime_entry(
                    stage.path / pending, directory=False, sid=mutation_lock._windows_current_user_sid(),
                    handle=msvcrt.get_osfhandle(descriptor),
                )
            async with aclosing(_verified_chunks(link, size, sha256, transport)) as chunks:
                if identity_file is not None:
                    await _decrypt_chunks(chunks, identity_file, output, managed=managed_identity)
                else:
                    async for chunk in chunks:
                        output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
            published_size = os.fstat(output.fileno()).st_size
            if not mutation_lock._same_directory_path(destination):
                raise CloudExportError("OUTPUT_FOLDER_CHANGED", "the export destination moved during download")
            if os.name == "nt":
                import msvcrt

                mutation_lock._windows_rename_handle(
                    msvcrt.get_osfhandle(output.fileno()), destination, filename, replace=True,
                )
            else:
                os.replace(pending, filename, src_dir_fd=stage.fd, dst_dir_fd=destination.fd)
            return published_size
        except BaseException:
            if os.name == "nt":
                import msvcrt

                mutation_lock._windows_delete_handle(msvcrt.get_osfhandle(output.fileno()))
            elif mutation_lock._same_file_entry(stage, pending, output.fileno()):
                os.unlink(pending, dir_fd=stage.fd)
            raise


async def download_export(config: CloudImportClientConfig, out_dir: Path, *, export_id: str | None = None,
                          identity_file: Path | None = None, request_new: bool = False, api=None, download_transport=None,
                          poll_seconds: float = POLL_SECONDS,
                          packing_deadline: float = PACKING_DEADLINE_SECONDS,
                          link_deadline: float = LINK_DEADLINE_SECONDS) -> dict:
    """Wait for the export, fetch its short-lived link, and keep the archive only if it verifies."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out_dir = out_dir.resolve()
    own_api = api is None
    if api is None:
        api = authorized_api_client(config)
    origin = config.api_base_url.rstrip("/")
    base = origin + "/api/evermatter/cloud/exports"
    managed_identity = request_new
    try:
        if request_new:
            export_id = str(uuid.UUID(export_id)) if export_id is not None else str(uuid.uuid4())
            identity_file = _identity_path(origin, export_id)
            recipient = await asyncio.to_thread(_request_recipient, identity_file)
            await _api_json(api, "POST", base, payload={
                "export_id": export_id, "format": PROTECTED_FORMAT, "recipient": recipient,
            })
        display = await _wait_until_ready(api, base, export_id, poll_seconds, packing_deadline)
        # The id becomes a file name, so it must be a UUID whatever the server sent.
        ready_id = str(uuid.UUID(display["export_id"]))
        if identity_file is None:
            managed = _identity_path(origin, ready_id)
            if managed.exists() or managed.is_symlink():
                identity_file = managed
                managed_identity = True
        if identity_file is not None:
            binding = await _issue_link(api, f"{base}/{ready_id}/link", poll_seconds, link_deadline, protected=True)
            link, size, sha256 = _protected_link(binding, ready_id)
        else:
            sha256 = str(display.get("archive_sha256") or "").lower()
            # A format check on a digest field: without a verifiable digest the archive is never kept.
            if len(sha256) != 64 or not all(char in string.hexdigits for char in sha256):
                raise CloudExportError("DIGEST_UNAVAILABLE", "the export record has no digest to verify against")
            size = display.get("archive_bytes")
            binding = await _issue_link(api, f"{base}/{ready_id}/link", poll_seconds, link_deadline, protected=False)
            if binding.get("format") == PROTECTED_FORMAT:
                raise CloudExportError("IDENTITY_REQUIRED", "provide the local identity for this encrypted export")
            link = binding["url"]
        final = out_dir / f"exomem-export-{ready_id}.zip"
        published_size = await _download(link, out_dir, final, size, sha256, download_transport, identity_file,
                                         managed_identity=managed_identity)
    finally:
        if own_api:
            await api.aclose()
    digest_field = "ciphertext_sha256" if identity_file is not None else "sha256"
    return {"export_id": ready_id, "path": str(final), "bytes": published_size, digest_field: sha256}


def _uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="evermatter cloud export",
        description="Download your Cloud export to a folder, verified against its recorded digest.")
    parser.add_argument("--out", type=Path, required=True, help="Folder that receives the archive.")
    parser.add_argument("--export-id", type=_uuid_text, help="Only download this export.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--identity", type=Path, help="Local age identity file for the encrypted export.")
    mode.add_argument("--request", action="store_true", help="Request an encrypted export with a key kept on this machine.")
    add_endpoint_arguments(parser)
    args = parser.parse_args(argv)
    export_id = args.export_id or (str(uuid.uuid4()) if args.request else None)
    try:
        config = CloudImportClientConfig(args.mcp_url, args.api_base_url, args.oauth_client_id)
        result = asyncio.run(download_export(config, args.out, export_id=export_id,
                                             identity_file=args.identity, request_new=args.request))
    except CloudExportError as error:
        print(json.dumps({"ok": False, "error": error.code, "message": error.message,
                          **({"export_id": export_id} if args.request else {})}))
        return 1
    except Exception as error:  # noqa: BLE001 -- a transport error message can contain the download link
        print(json.dumps({"ok": False, "error": type(error).__name__,
                          **({"export_id": export_id} if args.request else {})}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0

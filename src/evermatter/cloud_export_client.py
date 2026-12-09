"""Download the owner's Cloud export over OAuth: a verified archive, or no file."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shlex
import stat
import string
import subprocess
import time
import uuid
from contextlib import ExitStack, aclosing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx2

from . import cloud_address, mutation_lock, state_paths, vault_portability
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
PROG = "evermatter cloud export"


class CloudExportError(Exception):
    """A refusal whose code and message are safe to print: neither can carry the download link."""

    def __init__(self, code: str, message: str, *,
                 retry_after: str | None = None, status: int | None = None,
                 retry_after_ms: int | None = None):
        super().__init__(code)
        self.code = code
        self.message = message
        self.retry_after = retry_after
        self.status = status
        self.retry_after_ms = retry_after_ms


async def _api_json(api: httpx2.AsyncClient, method: str, url: str, *, payload: dict | None = None) -> tuple[int, dict]:
    response = await api.request(method, url, json=payload)
    if response.status_code == 404 and method == "GET":
        raise CloudExportError("EXPORTS_NOT_OFFERED", "this Cloud deployment does not offer exports yet",
                               status=response.status_code)
    if response.is_error:
        retry_after_ms = None
        try:
            hint = response.json()["error"]["retryAfterMs"]
        except (ValueError, KeyError, TypeError):
            hint = None
        if type(hint) is int and hint >= 0:
            retry_after_ms = hint
        raise CloudExportError(server_code(response), "the Cloud API refused the request",
                               status=response.status_code, retry_after_ms=retry_after_ms)
    return response.status_code, response.json()


async def _wait_until_ready(api: httpx2.AsyncClient, url: str, wanted: str | None, poll_seconds: float,
                            deadline_seconds: float, *, key_check=None, ended=None) -> dict:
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
            raise CloudExportError("EXPORT_EXPIRED", ended(state, display) if ended
                                   else "the export expired; request a new one")
        if state == "failed":
            raise CloudExportError("EXPORT_FAILED", ended(state, display) if ended
                                   else "the export failed; request a new one")
        if key_check is not None:
            key_check(display)
            key_check = None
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


def _managed_key(api_base: str, export_id: str) -> Path | None:
    """The managed key path for an export this machine holds; a dangling symlink counts as held."""
    managed = _identity_path(api_base, export_id)
    return managed if managed.exists() or managed.is_symlink() else None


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


def _validate_key_directory(path: Path) -> None:
    """Qualify the private key directory before any request leaves; mint nothing."""
    try:
        with _private_directory(path, create=True):
            pass
    except (OSError, mutation_lock.WindowsRuntimeDaclError):
        raise CloudExportError("IDENTITY_UNAVAILABLE", "the local export identity could not be prepared") from None


def _same_id_refusal() -> CloudExportError:
    return CloudExportError(
        "EXPORT_ID_EQUALS_REPLACE",
        "the new export's id (`--export-id`) must differ from the export `--replace` supersedes; "
        "rerun without `--export-id` to mint a fresh id")


async def _current_export(api: httpx2.AsyncClient, base: str) -> dict:
    """The cell's newest export display, as `GET .../exports` reports it."""
    _, body = await _api_json(api, "GET", base)
    return body["export"]


# A token that needs quoting takes double quotes where they are safe, so the paste also works in
# cmd.exe and Git Bash, which read a single-quoted literal differently from PowerShell. Where double
# quotes are not safe it takes a PowerShell single-quoted literal, which is inert; cmd.exe then
# passes the quotes through, and a path with a drive letter is refused, while a network path names a
# relative folder. Git Bash reads a doubled ASCII apostrophe in that literal as none, and a doubled
# typographic one as two. These are closed sets fixed by the shells' grammar, not a reading of what
# the owner meant.
# A backslash is not bare: Git Bash drops an unquoted one, so a Windows path always takes quotes.
# A network path keeps double quotes, which cmd.exe needs; Git Bash reads its leading `\\` as one
# backslash, so no one form serves all three shells there, and the Windows shells win.
_POWERSHELL_BARE = frozenset(string.ascii_letters + string.digits + "-_./:=")
# Inside double quotes PowerShell expands `$` and the backtick, cmd.exe expands `%`, an interactive
# Git Bash expands `!` from its history, and PowerShell reads the typographic double quotes
# (U+201C, U+201D, U+201E) as quotes that close the string.
_UNSAFE_IN_DOUBLE_QUOTES = frozenset("$`%!“”„")
# PowerShell reads the typographic single quotes as quotes too, so each is doubled like `'`.
_POWERSHELL_SINGLE_QUOTES = frozenset("'‘’‚‛")
# A line break would submit half a command and NUL cannot be pasted. A double quote inside a
# native argument reaches the program differently across PowerShell versions.
_POWERSHELL_REFUSED = frozenset('\0\r\n"')


def _quote_powershell(token: str) -> str:
    """One command token for pasting into PowerShell; ValueError when no safe form exists.

    It stays apart from install_hook._quote_windows: that one quotes for cmd.exe, and its
    tests pin its output.
    """
    chars = set(token)
    if _POWERSHELL_REFUSED & chars:
        raise ValueError("token cannot be written safely for PowerShell")
    if token and chars <= _POWERSHELL_BARE:
        return token
    unsafe = _UNSAFE_IN_DOUBLE_QUOTES
    if token.startswith("\\\\"):
        # `!` is unsafe only in Git Bash, which a network path already defeats; cmd.exe needs the double quotes.
        unsafe = unsafe - {"!"}
    if not unsafe & chars:
        # Final backslashes before the closing quote escape it in Git Bash and the C runtime. With the whole
        # run doubled, both read the run as written, and Windows reads doubled separators as one.
        run = token[len(token.rstrip("\\")):]
        return '"' + token + run + '"'
    doubled = "".join(char * 2 if char in _POWERSHELL_SINGLE_QUOTES else char for char in token)
    return f"'{doubled}'"


def _quote_arg(token: str) -> str:
    """Quote one command token for the shell this machine's terminal runs."""
    return _quote_powershell(token) if os.name == "nt" else shlex.quote(token)


def _command_advice(out_dir: Path, endpoint: list[str], prog: str, *args: str) -> str:
    """The command a refusal suggests, as inline code that a sentence can end on.

    A value this shell cannot take safely becomes `<OPTION>`, and the advice tells the owner to
    fill in the value they gave that option.
    """
    tokens = ["--out", str(out_dir), *args, *endpoint]
    quoted: list[str] = []
    fill_in: list[str] = []
    for position, token in enumerate(tokens):
        try:
            quoted.append(_quote_arg(token))
        except ValueError:
            option = tokens[position - 1]  # a value always follows its option; `--out` itself is safe
            quoted.append(f"<{option.lstrip('-').upper()}>")
            fill_in.append(f"<{option.lstrip('-').upper()}> with the value you gave `{option}`")
    advice = f"`{prog} {' '.join(quoted)}`"
    if fill_in:
        advice += (f" (fill in {', '.join(fill_in)}; that value has a character "
                   "that cannot be pasted safely into PowerShell)")
    return advice


def _given_endpoint_args(actions: list[argparse.Action], args: argparse.Namespace) -> list[str]:
    """The endpoint options the owner typed: the parsed value differs from the environment-fed default."""
    endpoint_args: list[str] = []
    for action in actions:
        value = getattr(args, action.dest)
        if value != action.default:
            endpoint_args += [action.option_strings[0], str(value)]
    return endpoint_args


# The Cloud export protocol fixes these display states. A message names only one of them, because the
# owner may paste the advice that follows it, and the state comes from the Cloud, which this client does not trust.
_DISPLAY_STATES = frozenset({"none", "packing", "ready", "failed", "expired"})


def _shown_state(display: dict) -> str:
    """The export's state as a message may print it: a protocol state, or a plain unknown."""
    state = display.get("state")
    return state if state in _DISPLAY_STATES else "in a state this client does not know"


def _replacement_effects(display: dict) -> list[str]:
    """What replacing an export does; every refusal that offers `--replace` prints these first."""
    effects = [
        "Replacing deletes the current archive; its download link stops working on every device, "
        "including one that still holds its key.",
        "The new export packs your data as it is when the job runs.",
        "It counts toward your daily export limit.",
    ]
    if display.get("pauses_assistants"):
        effects.append("Your assistants pause for a few minutes while it packs.")
    effects.append("The new key exists only on this machine, and nobody can recover it.")
    return effects


def _request_predecessor(display: dict, *, export_id: str, origin: str, out_dir: Path,
                         endpoint: list[str], prog: str) -> str | None:
    """The export a new protected request must name as its predecessor, or None.

    Only an expired protected export is superseded without confirmation: a failed export can
    still become ready before publication, so it asks like packing and ready do.
    """
    state = display.get("state")
    if state == "none" or display.get("format") != PROTECTED_FORMAT:
        return None
    newest = str(uuid.UUID(display["export_id"]))
    if newest == export_id:
        return None  # the newest export is the id this run requests: an exact retry
    # The Cloud export protocol fixes these display states; only expired can never become ready.
    if state == "expired":
        return newest
    effects = _replacement_effects(display)
    if state == "failed":
        # A failed export has no archive, so the download alternative would only loop.
        alternatives = ("It has no archive to download.\n"
                        f"To pack a fresh export in its place, run "
                        f"{_command_advice(out_dir, endpoint, prog, '--replace', newest)}.")
    elif _managed_key(origin, newest) is not None:
        alternatives = (f"This machine holds its key. To download it, run "
                        f"{_command_advice(out_dir, endpoint, prog, '--export-id', newest)}.\n"
                        f"To destroy it and pack a fresh export instead, run "
                        f"{_command_advice(out_dir, endpoint, prog, '--replace', newest)}.")
    else:
        alternatives = ("Only a device that holds its key can download it.\n"
                        f"To destroy it and pack a fresh export, run "
                        f"{_command_advice(out_dir, endpoint, prog, '--replace', newest)}.")
    raise CloudExportError(
        "REPLACE_NEEDS_CONFIRMATION",
        f"Your newest export is {newest} ({_shown_state(display)}); nothing was requested.\n"
        f"{alternatives}\n" + "\n".join(effects))


def _export_key_missing(export_id: str, display: dict, out_dir: Path, endpoint: list[str], prog: str, *,
                        lead: str, status: int | None = None) -> CloudExportError:
    """The refusal a protected export gets when this machine cannot decrypt it."""
    effects = _replacement_effects(display)
    message = "\n".join([
        lead,
        "Run this command on the device that requested it, or pass that device's key file with `--identity FILE`.",
        f"To destroy it and pack a fresh export with a new key on this machine, run "
        f"{_command_advice(out_dir, endpoint, prog, '--replace', export_id)}.",
        *effects,
    ])
    return CloudExportError("EXPORT_KEY_NOT_ON_THIS_MACHINE", message, status=status)


def _key_missing_check(origin: str, out_dir: Path, endpoint: list[str], prog: str):
    """The first-GET check a plain download runs before any wait: refuse a keyless protected export."""
    def check(display: dict) -> None:
        if display.get("format") != PROTECTED_FORMAT:
            return
        export_id = str(uuid.UUID(display["export_id"]))
        if _managed_key(origin, export_id) is not None:
            return
        raise _export_key_missing(
            export_id, display, out_dir, endpoint, prog,
            lead=f"Export {export_id} is encrypted and this machine holds no key for it.")
    return check


def _ended_advice(state: str, display: dict, out_dir: Path, endpoint: list[str], prog: str) -> str:
    """The next command a protected export that ended suggests; any other export gets the plain line."""
    try:
        export_id = str(uuid.UUID(display["export_id"]))
    except (KeyError, ValueError):
        export_id = None
    if export_id is None or display.get("format") != PROTECTED_FORMAT:
        return f"the export {state}; request a new one"
    if state == "failed":
        return (f"export {export_id} failed and has no archive to download; to pack a fresh export "
                f"in its place, run {_command_advice(out_dir, endpoint, prog, '--replace', export_id)}")
    return (f"export {export_id} expired; to request a fresh protected export, run "
            f"{_command_advice(out_dir, endpoint, prog, '--request')}")


def _unconfirmed_replace(out_dir: Path, endpoint: list[str], prog: str, export_id: str, replaces: str) -> CloudExportError:
    """The outcome of a replacement the Cloud never answered: the named retry is free and never replaces twice."""
    return CloudExportError(
        "EXPORT_UNCONFIRMED",
        f"The Cloud did not confirm the request, so export {replaces} may already be replaced. "
        f"Run {_command_advice(out_dir, endpoint, prog, '--replace', replaces, '--export-id', export_id)} to finish; "
        "it never replaces twice.")


async def _replacement_refused(api: httpx2.AsyncClient, base: str, error: CloudExportError, *,
                               export_id: str, replaces: str, out_dir: Path,
                               endpoint: list[str], prog: str) -> CloudExportError:
    """What a refused replacement POST means for the owner; one follow-up GET resolves a conflict."""
    if error.code == "EXPORT_CONFLICT" or error.code == "EXPORT_IN_PROGRESS":
        try:
            display = await _current_export(api, base)
        except (CloudExportError, httpx2.TransportError):
            return _unconfirmed_replace(out_dir, endpoint, prog, export_id, replaces)
        if display.get("format") != PROTECTED_FORMAT:
            return CloudExportError(
                "EXPORT_NOTHING_TO_REPLACE",
                f"You have no export to replace. Run {_command_advice(out_dir, endpoint, prog, '--request')}.",
                status=error.status)
        newest = str(uuid.UUID(display["export_id"]))
        if newest == export_id:
            # The conflict says NEW exists with another recipient, so this machine's key cannot open it.
            return _export_key_missing(
                newest, display, out_dir, endpoint, prog, status=error.status,
                lead=f"Export {newest} was requested with a key this machine does not hold.")
        if newest != replaces:
            return CloudExportError(
                "EXPORT_ALREADY_REPLACED",
                f"Export {replaces} is no longer your current export; {newest} is {_shown_state(display)}. "
                f"Nothing was replaced. To replace {newest}, run "
                f"{_command_advice(out_dir, endpoint, prog, '--replace', newest)}.",
                status=error.status)
        # OLD is still the open export, so the conflict means the new id is taken by another export.
        return CloudExportError(
            "EXPORT_ID_TAKEN",
            f"Export id {export_id} is already taken by another request; nothing was replaced. "
            f"Rerun {_command_advice(out_dir, endpoint, prog, '--replace', replaces)} "
            "— without `--export-id` it mints a fresh id.",
            status=error.status)
    if error.code == "RATE_LIMITED":
        retry_after = None
        if error.retry_after_ms is not None:
            try:
                retry_after = datetime.fromtimestamp(
                    time.time() + error.retry_after_ms / 1000, UTC,
                ).isoformat(timespec="seconds").replace("+00:00", "Z")
            except (OverflowError, OSError, ValueError):
                retry_after = None
        return CloudExportError(
            "RATE_LIMITED",
            f"You have reached the daily export limit. Nothing was replaced, and export {replaces} "
            f"is unchanged. You can export again after {retry_after or 'later'}.",
            retry_after=retry_after, status=error.status)
    if error.code == "INVALID_REQUEST":
        return CloudExportError("INVALID_REQUEST", "this Cloud does not offer export replacement yet",
                                status=error.status)
    if error.status is not None and error.status >= 500:
        return _unconfirmed_replace(out_dir, endpoint, prog, export_id, replaces)
    return error


async def _request_export(api: httpx2.AsyncClient, base: str, *, export_id: str, origin: str,
                          out_dir: Path, endpoint: list[str], prog: str, identity_file: Path) -> None:
    """POST a protected export request, superseding only an ended export; re-decide once on a race.

    The key directory is qualified before the first GET, and the key is minted only after the
    predecessor decision. Once a POST carries the key's recipient the file is kept: the POST's
    outcome can be unknown, and a concurrent exact retry can be the accepted use of the same key.
    """
    await asyncio.to_thread(_validate_key_directory, identity_file.parent)
    retried = False
    raced_decision = None
    recipient = None
    while True:
        display = await _current_export(api, base)
        decision = (display.get("export_id"), display.get("state"), display.get("format"))
        supersedes = _request_predecessor(display, export_id=export_id,
                                          origin=origin, out_dir=out_dir, endpoint=endpoint, prog=prog)
        if recipient is None:
            recipient = await asyncio.to_thread(_request_recipient, identity_file)
        payload = {"export_id": export_id, "format": PROTECTED_FORMAT, "recipient": recipient}
        if supersedes is not None:
            payload["supersedes_export_id"] = supersedes
        try:
            await _api_json(api, "POST", base, payload=payload)
            return
        except CloudExportError as error:
            if error.code != "EXPORT_IN_PROGRESS" and error.code != "EXPORT_CONFLICT":
                raise
            if retried:
                if error.code == "EXPORT_CONFLICT" and decision == raced_decision:
                    raise CloudExportError(
                        "EXPORT_ID_TAKEN",
                        f"Export id {export_id} is already taken by another request; nothing was requested. "
                        f"Rerun {_command_advice(out_dir, endpoint, prog, '--request')} "
                        "— without `--export-id` it mints a fresh id.",
                        status=error.status) from error
                error.message = ("another export is already being packed; nothing was requested"
                                 if error.code == "EXPORT_IN_PROGRESS"
                                 else "the newest export changed during the request; nothing was requested")
                raise
            raced_decision = decision
            retried = True


async def _request_replacement(api: httpx2.AsyncClient, base: str, *, export_id: str, replaces: str,
                               recipient: str, out_dir: Path, endpoint: list[str], prog: str) -> None:
    """POST the replacement of the export the owner named, and translate every refusal."""
    payload = {"export_id": export_id, "format": PROTECTED_FORMAT, "recipient": recipient,
               "supersedes_export_id": replaces}
    try:
        _, body = await _api_json(api, "POST", base, payload=payload)
    except httpx2.TransportError as error:
        raise _unconfirmed_replace(out_dir, endpoint, prog, export_id, replaces) from error
    except CloudExportError as error:
        translated = await _replacement_refused(api, base, error, export_id=export_id,
                                                replaces=replaces, out_dir=out_dir,
                                                endpoint=endpoint, prog=prog)
        raise translated from error
    accepted = body.get("export") or {}
    if accepted.get("export_id") != export_id or accepted.get("format") != PROTECTED_FORMAT:
        raise _unconfirmed_replace(out_dir, endpoint, prog, export_id, replaces)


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
                          identity_file: Path | None = None, request_new: bool = False,
                          replaces: str | None = None, endpoint: list[str] | None = None,
                          prog: str = PROG,
                          api=None, download_transport=None,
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
    managed_identity = request_new or replaces is not None
    endpoint = endpoint or []
    try:
        if managed_identity:
            export_id = str(uuid.UUID(export_id)) if export_id is not None else str(uuid.uuid4())
            if replaces is not None:
                replaces = str(uuid.UUID(replaces))
                if replaces == export_id:
                    raise _same_id_refusal()
            identity_file = _identity_path(origin, export_id)
            if replaces is not None:
                # The key is minted just before the POST and kept after it: a refusal can be
                # shared with, or uncertain beside, a concurrent exact retry that the Cloud accepted.
                recipient = await asyncio.to_thread(_request_recipient, identity_file)
                await _request_replacement(api, base, export_id=export_id, replaces=replaces,
                                           recipient=recipient, out_dir=out_dir,
                                           endpoint=endpoint, prog=prog)
            else:
                await _request_export(api, base, export_id=export_id, origin=origin, out_dir=out_dir,
                                      endpoint=endpoint, prog=prog, identity_file=identity_file)
        finish = _command_advice(out_dir, endpoint, prog, "--export-id", export_id) if managed_identity else None
        try:
            display = await _wait_until_ready(
                api, base, export_id, poll_seconds, packing_deadline,
                key_check=None if identity_file is not None else _key_missing_check(origin, out_dir, endpoint, prog),
                ended=lambda state, shown: _ended_advice(state, shown, out_dir, endpoint, prog))
            # The id becomes a file name, so it must be a UUID whatever the server sent.
            ready_id = str(uuid.UUID(display["export_id"]))
            if identity_file is None:
                managed = _managed_key(origin, ready_id)
                if managed is not None:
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
        except CloudExportError as error:
            if finish is not None and (error.code == "EXPORT_STILL_PACKING" or error.code == "LINK_PENDING"):
                verb = "the export is still packing" if error.code == "EXPORT_STILL_PACKING" \
                    else "the download link was not issued in time"
                error.message = f"{verb}; to finish, run {finish}"
            raise
    finally:
        if own_api:
            await api.aclose()
    digest_field = "ciphertext_sha256" if identity_file is not None else "sha256"
    result = {
        "export_id": ready_id, "path": str(final), "bytes": published_size, digest_field: sha256,
        "migration_loss": vault_portability.MARKDOWN_EXPORT_MIGRATION_LOSS,
    }
    if replaces is not None:
        result["replaces_export_id"] = replaces
    return result


def _uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Download your Cloud export to a folder, verified against its recorded digest.")
    parser.add_argument("--out", type=Path, required=True, help="Folder that receives the archive.")
    parser.add_argument("--export-id", type=_uuid_text,
                        help="Only download this export; with --request/--replace, the new request's id.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--identity", type=Path, help="Local age identity file for the encrypted export.")
    mode.add_argument("--request", action="store_true", help="Request an encrypted export with a key kept on this machine.")
    mode.add_argument("--replace", type=_uuid_text, metavar="EXPORT_ID",
                      help="Request an encrypted export that supersedes this one, with a new key on this machine.")
    endpoint_actions = add_endpoint_arguments(parser)
    args = parser.parse_args(argv)
    export_id = args.export_id or (str(uuid.uuid4()) if args.request or args.replace else None)
    ids = {**({"export_id": export_id} if args.request or args.replace else {}),
           **({"replaces_export_id": args.replace} if args.replace else {})}
    endpoint = _given_endpoint_args(endpoint_actions, args)
    if args.replace is not None and export_id == args.replace:
        error = _same_id_refusal()
        print(json.dumps({"ok": False, "error": error.code, "message": error.message, **ids}))
        return 1
    try:
        config = CloudImportClientConfig(args.mcp_url, args.api_base_url, args.oauth_client_id)
        result = asyncio.run(download_export(config, args.out, export_id=export_id,
                                             identity_file=args.identity, request_new=args.request,
                                             replaces=args.replace, endpoint=endpoint, prog=parser.prog))
    except CloudExportError as error:
        print(json.dumps({"ok": False, "error": error.code, "message": error.message,
                          **({"retry_after": error.retry_after} if error.retry_after else {}),
                          **ids}))
        return 1
    except Exception as error:  # noqa: BLE001 -- a transport error message can contain the download link
        print(json.dumps({"ok": False, "error": type(error).__name__, **ids}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0

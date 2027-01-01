"""The session `evermatter agenda` opens for itself when no token file is set: minted, used once, revoked.

The command mints a local owner session through the same authority as `evermatter auth issue-local`, labelled
with `CLIENT_ID` and expiring `GRACE_S` after the call's deadline. It sends that session's token with its one
request, then revokes and deletes the session when the request ends, whatever its outcome, and removes up to
`SWEEP_LIMIT` sessions that earlier runs left behind. The token stays in this process: it is never written to disk
or printed. A run killed mid-call leaves a session that expires by itself, and a later call removes it.

Everything stays inside the call's deadline: the setup, the mint and the request end `CLEANUP_RESERVE_S` before it,
and the cleanup gets what remains.

It reads the session settings as the service does: each setting from the environment, else from the service's
`service.env`, and never from a `.env` in the folder it runs in. It imports the session settings and store, but no
vault code (except the guard of a file that an exported `FASTMCP_ENV_FILE` names): the store holds sessions, not notes.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from . import fastmcp_env
from ._hooks import evermatter_local_credentials as credentials

#: The client label of the command's own session. It reaches the service's access log lines and
#: `evermatter auth sessions`, so it names the read and nothing about the caller.
CLIENT_ID = "agenda-read"
#: How long the session outlives the call's deadline. The service may still check it while it finishes an answer
#: the command stopped waiting for; a run killed mid-call leaves a session that expires this soon after.
GRACE_S = 15.0
#: The part of the deadline kept for the cleanup after the request, at most a quarter of the whole deadline.
#: A session the cleanup cannot reach in time still expires by itself, and a later call removes it.
CLEANUP_RESERVE_S = 1.0
#: How many ended sessions of earlier runs each call removes. More than one, so the store shrinks after kills.
SWEEP_LIMIT = 3
_REVOKE_REASON = "agenda-read-finished"
#: Every mint failure leads with this remedy. A failed mint never suggests handing the caller the signing key, or
#: loosening `service.env`'s permissions: that key forges any owner session, so a script that cannot read the
#: service's settings keeps a token file instead.
_REMEDY = ("set EVERMATTER_LOCAL_TOKEN_FILE to a token from `evermatter auth issue-local`, or run the command as "
           "the service's user")

#: `read(lane, deadline, own_session=True)`: the census read, told that the bearer is this command's own session.
Reader = Callable[..., tuple[int, dict]]
#: Why a line of `service.env` tells this command nothing, and how to write one that does.
#: The remedy keeps the value that the service has: another signing key would end its sessions.
_READ_DIFFERENTLY = ("in a way that the service reads differently; to keep the service's value, write the line as "
                     "NAME=\"value\", where the quotes hold everything that stands after = now, except quotes around the "
                     "whole of it, with a \\ before each \\ and each \" inside; a \\\\ or \\\" that stood inside such "
                     "quotes stays as it is; if it holds ${, set the name in this command's environment instead; a "
                     "line with export sets nothing for the service, so remove it or drop the word export")
_UNKNOWN_HOME = f"sets FASTMCP_HOME to a path that is not a full one, or {_READ_DIFFERENTLY}"
_NO_SESSION_BY_DEADLINE = "the command could not open its own session by the call's deadline; it sent no request"


class _Unavailable(Exception):
    def __init__(self, cause: str, message: str) -> None:
        super().__init__(message)
        self.cause, self.message = cause, message


def read_with_own_session(read: Reader, deadline: float) -> tuple[int, dict]:
    """Mint a session, run `read` with its lane, clean up, and return `read`'s outcome, all by `deadline`.

    A failed cleanup leaves the outcome as it is and adds `diagnostics.local_session` to the envelope.
    """
    from . import agenda_client

    work_deadline = deadline - min(CLEANUP_RESERVE_S, (deadline - time.monotonic()) / 4)
    try:
        # The port lookup reads service.env too, so it runs inside the bounded setup, after that file's own checks.
        setup = agenda_client.within(_setup, work_deadline)
    except _Unavailable as error:
        return agenda_client.refusal("LOCAL_SESSION_UNAVAILABLE", error.message, cause=error.cause)
    except Exception as error:  # noqa: BLE001 - a script reads one JSON envelope, never a traceback
        return agenda_client.refusal("AGENDA_READ_FAILED",
                                     f"the command could not open its own session: {type(error).__name__}")
    if setup is None:
        return agenda_client.deadline_passed(_NO_SESSION_BY_DEADLINE)
    if isinstance(setup, credentials.LocalMiss):
        return agenda_client.refusal("LOCAL_SERVICE_UNREACHABLE", setup.message, cause=setup.cause)
    try:
        return asyncio.run(_mint_read_revoke(*setup, read, work_deadline, deadline))
    except _Unavailable as error:
        return agenda_client.refusal("LOCAL_SESSION_UNAVAILABLE", error.message, cause=error.cause)


def _setup():
    """The session authority, owner identity and listener origin; or the listener miss when no port is set."""
    authority, identity = _authority()
    origin, miss = credentials.listener_origin()
    return miss if origin is None else (authority, identity, origin)


def _authority():
    """The local session authority and owner identity, from the environment, else from `service.env`."""
    from . import env_compat

    fastmcp_env.ignore_working_folder()
    path, unknown = credentials.service_env_path(), False
    try:
        settings, conflicts, elsewhere, differing = _read_service_env()
    except (OSError, UnicodeDecodeError) as error:
        reason = error.strerror if isinstance(error, OSError) and error.strerror else "not valid UTF-8"
        raise _Unavailable("session_settings", f"this user cannot read the service's settings file {path} "
                           f"({reason}); {_REMEDY}") from None
    if settings is not None:
        if conflicts:
            names = ", ".join(f"{conflict.alias} and {conflict.canonical}" for conflict in conflicts)
            raise _Unavailable("session_settings", f"the service's settings file {path} sets {names} to different "
                               "values; keep one name for each setting")
        if names := [name for name in differing if name != "FASTMCP_HOME" and name not in os.environ]:
            raise _Unavailable("session_settings", f"{path} sets {' and '.join(names)} {_READ_DIFFERENTLY}")
        # The environment keeps what it sets, as the port lookup does; the file fills each gap.
        settings, unknown = _without_unknown_home(_yield_to_chosen_store(settings), differing)
        env_compat.apply_settings(settings, override=False)
    env_compat.promote_legacy()
    try:
        env_compat.refuse_process_conflicts(every_setting=True)
    except env_compat.SettingsConflict as conflict:
        raise _Unavailable("session_settings", str(conflict)) from None
    if (elsewhere or unknown) and not _store_is_named():
        said = f"sets {fastmcp_env.FILE_SETTING}" if elsewhere else _UNKNOWN_HOME
        raise _Unavailable("session_settings", f"{path} {said}, so the service's session "
                           "store is unknown; set FASTMCP_HOME to the full path of the service's fastmcp folder")
    # After the settings are in place: the session store's folder is read from them when fastmcp loads.
    from . import session_settings
    from .auth_sessions import SessionStoreUnavailable

    try:
        identity = session_settings.local_owner_identity()
        authority = session_settings.build_local_session_authority()
    except (SessionStoreUnavailable, OSError) as error:
        raise _Unavailable("session_store", _store_message(error)) from None
    except (RuntimeError, ValueError) as error:
        raise _Unavailable("session_settings", f"{error}; {_REMEDY}") from None
    return authority, identity


def take_service_store() -> tuple[str | None, tuple[str, str]]:
    """Find the local session store where the service does, for `evermatter auth`; call it before fastmcp loads.

    It fills only the gaps in the `FASTMCP_*` settings, from `service.env`: that command takes every other setting
    from its own environment. Returns why the service's store is unknown, or None, and the shared storage that
    `service.env` selects (`storage_identity`), which that command must have from elsewhere.
    """
    from . import env_compat

    fastmcp_env.ignore_working_folder()
    path, problem = credentials.service_env_path(), None
    try:
        settings, _, elsewhere, differing = _read_service_env()
    except (OSError, UnicodeDecodeError) as error:
        settings, elsewhere, differing, problem = None, False, [], f"cannot read {path} ({type(error).__name__})"
    else:
        if settings is None and os.environ.get("EVERMATTER_SERVICE_ENV", "").strip():
            problem = f"EVERMATTER_SERVICE_ENV names {path}, which is not a file"
    store = {name: value for name, value in (settings or {}).items() if env_compat.is_fastmcp_setting(name)}
    store, unknown = _without_unknown_home(_yield_to_chosen_store(store), differing)
    env_compat.apply_settings(store, override=False)
    from .session_settings import storage_identity

    shared = storage_identity(settings or {})
    if (elsewhere or unknown) and not shared[0] and not _store_is_named():
        problem = f"{path} sets {fastmcp_env.FILE_SETTING}" if elsewhere else f"{path} {_UNKNOWN_HOME}"
    if "EVERMATTER_OAUTH_STORAGE_URL" in differing:
        problem = f"{path} sets EVERMATTER_OAUTH_STORAGE_URL or its namespace {_READ_DIFFERENTLY}"
    return problem, shared


def _store_is_named() -> bool:
    """Whether the environment, which holds the settings of `service.env` by now, or its chosen file names the store."""
    from .session_settings import storage_identity

    return bool(storage_identity(os.environ)[0]) or any(
        chosen_home(held) is not None for held in (os.environ, _read_chosen_file()))


def store_home(settings: Mapping[str, str]) -> str | None:
    """The `FASTMCP_HOME` that `settings` holds in any case, as fastmcp reads it, or None."""
    return next((value for name, value in settings.items() if name.upper() == "FASTMCP_HOME"), None)


def chosen_home(settings: Mapping[str, str]) -> str | None:
    """The `FASTMCP_HOME` that names a store in `settings`, or None: an empty one counts as unset."""
    home = store_home(settings)
    return home if home and home.strip() else None


def _without_unknown_home(settings: dict[str, str], differing: list[str]) -> tuple[dict[str, str], bool]:
    """`settings` of `service.env` without a `FASTMCP_HOME` that this command cannot place, and whether one is unknown.

    The service reads a path that is not a full one from its own working folder, and this command would read it from
    the caller's. A home among the `differing` settings has another value for the service.
    """
    home = store_home(settings)
    if "FASTMCP_HOME" not in differing and (home is None or os.path.isabs(home)):
        return settings, False
    return {name: value for name, value in settings.items() if name.upper() != "FASTMCP_HOME"}, True


def _yield_to_chosen_store(settings: dict[str, str]) -> dict[str, str]:
    """`settings` without `FASTMCP_HOME` when the environment, or the file its `FASTMCP_ENV_FILE` names, sets it."""
    if chosen_home(os.environ) is None and chosen_home(_read_chosen_file()) is None:
        return settings
    return {name: value for name, value in settings.items() if name.upper() != "FASTMCP_HOME"}


def _read_chosen_file() -> dict[str, str]:
    """The settings of the file that an exported `FASTMCP_ENV_FILE` names; a file inside a vault counts for nothing.

    Only a caller that exported the name reaches the guard, whose import loads vault code.
    """
    from . import env_compat

    chosen = os.environ.get("FASTMCP_ENV_FILE", "").strip()
    if not chosen or chosen == os.devnull:
        return {}
    from .dotenv_guard import dotenv_load_guard

    path = dotenv_load_guard(Path(chosen).expanduser())
    if path is None:
        os.environ["FASTMCP_ENV_FILE"] = os.devnull  # fastmcp reads the same file when it loads
        return {}
    return env_compat.dotenv_settings(path)[0] if path.is_file() else {}


def _read_service_env():
    """The installer's `service.env` settings and conflicts, or `None` and `()` without one; whether a line of it sends
    the service's fastmcp to another file, which may name the session store; and the names of the store and key settings
    that the service reads with another value (`_differing`).

    Not through `dotenv_guard`, which imports vault code. It resolves the path itself and takes none, so the loader
    invariant's exemption for it cannot pass another file.
    """
    from . import env_compat

    path = credentials.service_env_path()
    # is_file() itself raises PermissionError on Python 3.11 to 3.13 when a folder on the path is closed.
    if path is None or not path.is_file():
        return None, (), False, []
    given = env_compat.service_file_settings(path.read_text(encoding="utf-8"))
    # `dotenv_settings` drops the line; one that needs the environment has the value None.
    elsewhere = any(name.upper() == fastmcp_env.FILE_SETTING and value not in ("", os.devnull)
                    for name, value in (*env_compat.compared_settings(path).items(), *given.items()))
    settings, conflicts = env_compat.dotenv_settings(path)
    return settings, conflicts, elsewhere, _differing(settings, env_compat.rename_settings(given)[0])


def _differing(settings: Mapping[str, str], given: Mapping[str, str]) -> list[str]:
    """The settings of the session store and its key that this command, with `settings`, and the service, which is
    `given` its own reading of the same file, do not hold with one same value."""
    from .session_settings import storage_identity

    homes = {tuple({value for name, value in held.items() if name.upper() == "FASTMCP_HOME"}) for held in (settings, given)}
    key = "EVERMATTER_JWT_SIGNING_KEY"
    return [name for name, differs in (
        ("FASTMCP_HOME", len(homes) > 1 or any(len(home) > 1 for home in homes)),
        ("EVERMATTER_OAUTH_STORAGE_URL", storage_identity(settings) != storage_identity(given)),
        (key, settings.get(key) != given.get(key)),
    ) if differs]


def _store_message(error: BaseException) -> str:
    return (f"the session store cannot issue a session ({type(error).__name__}); {_REMEDY}, or check the session "
            "storage settings and that the store is reachable")


async def _mint_read_revoke(
    authority, identity, origin: str, read: Reader, work_deadline: float, deadline: float,
) -> tuple[int, dict]:
    from . import agenda_client
    from .session_settings import LOCAL_SCOPES

    left = work_deadline - time.monotonic()
    if left <= 0:
        return agenda_client.deadline_passed(_NO_SESSION_BY_DEADLINE)
    try:
        # A mint cut short leaves records that expire with the session; a later call's sweep removes them.
        bearer, record = await asyncio.wait_for(
            authority.issue_expiring(
                client_id=CLIENT_ID, scopes=LOCAL_SCOPES, identity=identity,
                ttl_seconds=deadline - time.monotonic() + GRACE_S,
            ),
            timeout=left,
        )
    except TimeoutError:
        return agenda_client.deadline_passed(_NO_SESSION_BY_DEADLINE)
    except Exception as error:  # noqa: BLE001 - any mint failure is the store's; the setup checked the settings
        raise _Unavailable("session_store", _store_message(error)) from None
    try:
        code, envelope = await asyncio.to_thread(
            read, credentials.Lane("local", origin, bearer), work_deadline, own_session=True)
    finally:
        problem = await _clean_up(authority, record, deadline)
    if problem is not None:
        diagnostics = envelope.setdefault("diagnostics", {})
        if isinstance(diagnostics, dict):
            diagnostics["local_session"] = problem
    return code, envelope


async def _clean_up(authority, record, deadline: float) -> dict | None:
    """Revoke and delete the command's session, then sweep earlier runs' leftovers, by `deadline`.

    Returns None when all of it happened, else the problem for `diagnostics.local_session`.
    """
    revoked = deleted = False
    skipped = 0

    async def clean_up() -> None:
        nonlocal revoked, deleted, skipped
        revoked = await authority.tombstone(record.session_id, reason=_REVOKE_REASON)
        deleted = revoked and await authority.delete_expiring(record.session_id, client_id=CLIENT_ID)
        _, skipped = await authority.sweep_expiring(CLIENT_ID, limit=SWEEP_LIMIT)

    failure = None
    try:
        await asyncio.wait_for(clean_up(), timeout=max(0.0, deadline - time.monotonic()))
    except Exception as error:  # noqa: BLE001 - the census stands whatever the cleanup meets; diagnostics say so
        failure = type(error).__name__
    problem = _problem(record, revoked=revoked, deleted=deleted, failure=failure)
    if skipped:
        problem = problem or {"code": "LOCAL_SESSION_LEDGER_UNREADABLE", "message": "the command's own session "
                              "was removed, but records that earlier runs left are corrupt; they hold no usable "
                              "session, stay in the session store and are skipped on every call; while they stay, "
                              "`evermatter auth sessions` cannot list sessions, so remove them from the session "
                              "store"}
        problem["skipped_ledger_entries"] = skipped
    return problem


def _problem(record, *, revoked: bool, deleted: bool, failure: str | None) -> dict | None:
    if deleted:
        if failure is None:
            return None
        return {"code": "LOCAL_SESSION_SWEEP_FAILED", "message": "the command's own session was removed, but "
                f"removing sessions that earlier runs left behind failed ({failure}); a later call retries"}
    expires = datetime.fromtimestamp(record.expires_at, UTC).isoformat(timespec="seconds")
    if revoked:
        return {
            "code": "LOCAL_SESSION_NOT_REMOVED",
            "message": f"the command's own session was revoked, but its record stays in the session store "
                       f"({failure or 'record_kept'}); a later call removes it",
            "session_id": record.session_id,
        }
    return {
        "code": "LOCAL_SESSION_NOT_REVOKED",
        "message": f"the command's own session was not revoked ({failure or 'session_not_found'}); it expires by "
                   f"itself at {expires}, and a later call removes it, or end it now with "
                   f"`evermatter auth revoke -- {record.session_id}`",
        "session_id": record.session_id,
        "expires_at": expires,
    }

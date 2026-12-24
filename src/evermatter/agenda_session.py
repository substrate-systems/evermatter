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

    path = credentials.service_env_path()
    try:
        settings, conflicts = _read_service_env()
    except (OSError, UnicodeDecodeError) as error:
        reason = error.strerror if isinstance(error, OSError) and error.strerror else "not valid UTF-8"
        raise _Unavailable("session_settings", f"this user cannot read the service's settings file {path} "
                           f"({reason}); {_REMEDY}") from None
    if settings is not None:
        if conflicts:
            names = ", ".join(f"{conflict.alias} and {conflict.canonical}" for conflict in conflicts)
            raise _Unavailable("session_settings", f"the service's settings file {path} sets {names} to different "
                               "values; keep one name for each setting")
        # The environment keeps what it sets, as the port lookup does; the file fills each gap.
        env_compat.apply_settings(_yield_to_chosen_store(settings), override=False)
    ignore_working_folder()
    env_compat.promote_legacy()
    try:
        env_compat.refuse_process_conflicts(every_setting=True)
    except env_compat.SettingsConflict as conflict:
        raise _Unavailable("session_settings", str(conflict)) from None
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


def ignore_working_folder() -> None:
    """Keep fastmcp from reading a `.env` in the current folder; call it before fastmcp loads.

    fastmcp reads that file unless `FASTMCP_ENV_FILE` names another one, so a `FASTMCP_HOME` in it moved the session
    store away from the service's. A `FASTMCP_ENV_FILE` that is already set stays, as the caller's own choice.
    """
    os.environ.setdefault("FASTMCP_ENV_FILE", os.devnull)


def take_service_store() -> str | None:
    """Find the local session store where the service does, for `evermatter auth`; call it before fastmcp loads.

    It fills only the gaps in the `FASTMCP_*` settings, from `service.env`: that command takes every other setting
    from its own environment. Returns why the file could not be used, or None.
    """
    from . import env_compat

    path, problem = credentials.service_env_path(), None
    try:
        settings, _ = _read_service_env()
    except (OSError, UnicodeDecodeError) as error:
        settings, problem = None, f"cannot read {path} ({type(error).__name__})"
    else:
        if settings is None and os.environ.get("EVERMATTER_SERVICE_ENV", "").strip():
            problem = f"EVERMATTER_SERVICE_ENV names {path}, which is not a file"
    store = {name: value for name, value in (settings or {}).items() if is_store_setting(name)}
    env_compat.apply_settings(_yield_to_chosen_store(store), override=False)
    ignore_working_folder()
    return problem


def is_store_setting(name: str) -> bool:
    """Whether fastmcp reads this setting, in any case: its `home` holds the local session store."""
    return name.upper().startswith("FASTMCP_")


def store_home(settings: Mapping[str, str]) -> str | None:
    """The `FASTMCP_HOME` that `settings` holds in any case, as fastmcp reads it, or None."""
    return next((value for name, value in settings.items() if name.upper() == "FASTMCP_HOME"), None)


def _yield_to_chosen_store(settings: dict[str, str]) -> dict[str, str]:
    """`settings` without `FASTMCP_HOME` when the environment, or the file its `FASTMCP_ENV_FILE` names, sets it."""
    if store_home(os.environ) is None and store_home(_read_chosen_file()) is None:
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
    """The installer's `service.env` settings and conflicts, or `(None, ())` without one.

    Not through `dotenv_guard`, which imports vault code. It resolves the path itself and takes none, so the loader
    invariant's exemption for it cannot pass another file.
    """
    from . import env_compat

    path = credentials.service_env_path()
    # is_file() itself raises PermissionError on Python 3.11 to 3.13 when a folder on the path is closed.
    return env_compat.dotenv_settings(path) if path is not None and path.is_file() else (None, ())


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

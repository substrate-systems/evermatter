"""`evermatter agenda`: print the owner's whole agenda, read by the running service, as one JSON object.

It finds the service's local listener as the hooks do and posts to `/api/read_agenda`. With
`EVERMATTER_LOCAL_TOKEN_FILE` set it sends that token. Without it, it opens its own local owner session for the one
request, then revokes and deletes it after the answer (`agenda_session`). Its code imports the standard library,
the hook module and, for its own session, the session settings and store, but no vault code; it never binds, opens
or lists a vault, so a scheduled script can run it whatever `EVERMATTER_VAULT_PATH` says.

Exit codes:
- 0 with the service's success envelope, `complete: false` included;
- 1 with one error envelope when there is no census: `LOCAL_SERVICE_UNREACHABLE`, `LOCAL_SESSION_UNAVAILABLE`,
  `LOCAL_SERVICE_REFUSED`, the service's own refusal, `AGENDA_DEADLINE_PASSED`, or `AGENDA_READ_FAILED`;
- 2 for a usage error.
"""

from __future__ import annotations

import argparse
import http.client
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from ._hooks import evermatter_local_credentials as credentials

#: The whole call's default deadline, counted from the entry module's first statement. It leaves two seconds
#: of a 20-second scheduler budget for the interpreter's own start-up, which runs before that clock.
DEFAULT_DEADLINE_S = 18.0
ROUTE = "/api/read_agenda"
# The listener's own refusal reason is short; a cap keeps a stray body from filling the envelope.
_REASON_CHARS = 200


def run(argv: list[str], *, started: float) -> int:
    """Run the subcommand: `started` is the `time.monotonic()` instant its deadline counts from."""
    parser = argparse.ArgumentParser(
        prog="evermatter agenda",
        description="Print the owner's whole agenda from the running service as one JSON object.",
        epilog="With EVERMATTER_LOCAL_TOKEN_FILE set, the command sends that token. Without it, the command opens "
               "its own short-lived session for this one call, from the service's settings, and ends it after the "
               "answer, so a script needs no token file.",
    )
    parser.add_argument(
        "--deadline", type=float, default=DEFAULT_DEADLINE_S, metavar="SECONDS",
        help=f"end the call after this many seconds; at most the default, {DEFAULT_DEADLINE_S:g}",
    )
    arguments = parser.parse_args(argv)
    if not 0 < arguments.deadline <= DEFAULT_DEADLINE_S:
        parser.error(f"--deadline must be more than 0 and at most {DEFAULT_DEADLINE_S:g} seconds")
    deadline = started + arguments.deadline
    # Bounded too: the lookup reads the token file and, with no exported port, service.env, either of which can hang.
    lane, miss = within(credentials.local_listener, deadline) or (None, None)
    if miss is None and lane is None:
        code, envelope = deadline_passed("the listener's settings could not be read by the call's deadline; "
                                         "it sent no request")
    elif lane is not None:
        code, envelope = read(lane, deadline)
    elif miss.cause == "no_token_file":
        from . import agenda_session  # only here: a set token file needs no session code

        code, envelope = agenda_session.read_with_own_session(read, deadline)
    else:
        code, envelope = refusal("LOCAL_SERVICE_UNREACHABLE", miss.message, cause=miss.cause)
    _print(envelope)
    return code


def read(lane: credentials.Lane, deadline: float, *, own_session: bool = False) -> tuple[int, dict]:
    """Post to the census route through `lane` by `deadline`, and return the exit code and the envelope to print.

    `own_session` says the bearer is the session this command opened, which changes what a refusal tells the caller.
    """
    try:
        status, body = _post(lane.request(lane.origin + ROUTE, b"{}"), deadline)
    except (OSError, http.client.HTTPException) as error:
        # urllib wraps a failure before the answer's headers in URLError, and raises one after them as is.
        reason = error.reason if isinstance(error, urllib.error.URLError) else error
        if isinstance(reason, TimeoutError):
            return deadline_passed()
        return refusal("LOCAL_SERVICE_UNREACHABLE", f"no service answered on {lane.origin}: {type(reason).__name__}")
    except Exception as error:  # noqa: BLE001 - a script reads one JSON envelope, never a traceback
        # Only the type: an exception's text may carry the request, and so the token.
        return refusal("AGENDA_READ_FAILED", f"the call to {lane.origin} failed unexpectedly: {type(error).__name__}")
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    if status == 403:
        # The local door answers 403 only for its own ingress check, before it reads any bearer.
        why = answer.get("reason") if isinstance(answer, dict) else None
        why = why[:_REASON_CHARS] if isinstance(why, str) else None
        return refusal("LOCAL_SERVICE_REFUSED", f"the listener on {lane.origin} refused the call at its door with "
                       f"HTTP 403{f' ({why})' if isinstance(why, str) else ''}, before it checked any credential; "
                       "check that EVERMATTER_LOCAL_PORT names the service's local listener, and that nothing "
                       "between this command and that listener, such as a proxy, changes the request")
    if status == 401 and own_session:
        return refusal("LOCAL_SERVICE_REFUSED", "the running service refused the session this command opened "
                       "with HTTP 401, so the command and the service read different session settings; unset any "
                       "EVERMATTER_JWT_SIGNING_KEY, EVERMATTER_GITHUB_USER_ID, FASTMCP_HOME or other session "
                       "storage setting this environment exports, since it overrides service.env; restart the "
                       "service if service.env changed after it started; or run this command as the service's "
                       "user, since another user's session store is its own", cause="session_settings_differ")
    if status == 401:
        return refusal("LOCAL_SERVICE_REFUSED", "the local listener refused the token with HTTP 401; issue a new "
                       "one with `evermatter auth issue-local`, or unset EVERMATTER_LOCAL_TOKEN_FILE so the "
                       "command opens its own session")
    if isinstance(answer, dict) and answer.get("success") is True and status == 200:
        return 0, answer
    if isinstance(answer, dict) and answer.get("success") is False and isinstance(answer.get("error"), dict):
        return 1, answer  # the service's own refusal, unchanged
    return refusal("LOCAL_SERVICE_UNREACHABLE",
                   f"the service on {lane.origin} answered HTTP {status} with no census and no refusal")


def deadline_passed(message: str = "the service did not answer by the call's deadline") -> tuple[int, dict]:
    return refusal("AGENDA_DEADLINE_PASSED", message)


def refusal(code: str, message: str, *, cause: str | None = None) -> tuple[int, dict]:
    error = {"code": code, "message": message}
    if cause is not None:
        error["details"] = {"cause": cause}
    return 1, {"success": False, "error": error}


def within(work: Callable, deadline: float):
    """Run `work` by `deadline` and return its result, or None when the deadline passes first.

    So `work` must never return None: a caller could not tell its answer from a deadline that passed.

    A daemon thread, so work stuck on a file, an import or a socket cannot hold the process past the deadline.
    """
    outcome: list = []

    def run() -> None:
        try:
            outcome.append((True, work()))
        except BaseException as error:  # noqa: BLE001 - handed to the caller's thread as is
            outcome.append((False, error))

    thread = threading.Thread(target=run, name="agenda-bounded", daemon=True)
    thread.start()
    thread.join(max(0.0, deadline - time.monotonic()))
    if not outcome:
        return None
    succeeded, value = outcome[0]
    if not succeeded:
        raise value
    return value


def _post(request: urllib.request.Request, deadline: float) -> tuple[int, bytes]:
    """Send the lane's request with no proxy and no redirect, bounded as a whole by `deadline`.

    An HTTP error status returns with its own body, which may hold the service's refusal; a transport failure
    raises, and `TimeoutError` says the deadline passed.
    """
    # The hook module's no-redirect handler: a redirect would carry the token to another URL.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), credentials._NoRedirect())

    def exchange() -> tuple[int, bytes]:
        try:
            with opener.open(request, timeout=max(0.001, deadline - time.monotonic())) as response:
                return response.getcode(), response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()

    # Not a socket timeout: it bounds each socket operation, so an answer trickled a byte at a time would run on.
    answer = within(exchange, deadline)
    if answer is None:
        raise TimeoutError("the deadline passed")
    return answer


def _print(envelope: dict) -> None:
    # ASCII escapes, so a title in any script prints on a stdout of any encoding, such as a cp1252 console.
    sys.stdout.write(json.dumps(envelope) + "\n")
    sys.stdout.flush()

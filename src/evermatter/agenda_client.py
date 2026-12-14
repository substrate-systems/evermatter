"""`evermatter agenda`: print the owner's whole agenda, read by the running service, as one JSON object.

It finds the service's local listener as the hooks do and posts to `/api/read_agenda`. With
`EVERMATTER_LOCAL_TOKEN_FILE` set it sends that token. Without it, it opens its own local owner session for the one
request, then revokes and deletes it after the answer (`agenda_session`). Its code imports the standard library,
the hook module and, for its own session, only the session settings and store; it never binds, opens or lists a
vault, so a scheduled script can run it whatever `EVERMATTER_VAULT_PATH` says.

Exit codes:
- 0 with the service's success envelope, `complete: false` included;
- 1 with one error envelope when there is no census: `LOCAL_SERVICE_UNREACHABLE`, `LOCAL_SESSION_UNAVAILABLE`,
  `LOCAL_SERVICE_REFUSED`, the service's own refusal, `AGENDA_DEADLINE_PASSED`, or `AGENDA_READ_FAILED`;
- 2 for a usage error.
"""

from __future__ import annotations

import argparse
import http.client
import io
import json
import socket
import sys
import time
import urllib.error
import urllib.request

from ._hooks import evermatter_local_credentials as credentials

#: The whole call's default deadline, counted from the entry module's first statement. It leaves two seconds
#: of a 20-second scheduler budget for the interpreter's own start-up, which runs before that clock.
DEFAULT_DEADLINE_S = 18.0
ROUTE = "/api/read_agenda"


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
    lane, miss = credentials.local_listener()
    if lane is not None:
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
    if status in (401, 403) and own_session:
        return refusal("LOCAL_SERVICE_REFUSED", f"the running service refused the session this command opened "
                       f"with HTTP {status}, so the command and the service read different session settings; "
                       "unset any EVERMATTER_JWT_SIGNING_KEY, EVERMATTER_GITHUB_USER_ID or session storage "
                       "setting this environment exports, since it overrides service.env, or restart the service "
                       "if service.env changed after it started", cause="session_settings_differ")
    if status in (401, 403):
        return refusal("LOCAL_SERVICE_REFUSED", f"the local listener refused the token with HTTP {status}; "
                       "issue a new one with `evermatter auth issue-local`, or unset EVERMATTER_LOCAL_TOKEN_FILE "
                       "so the command opens its own session")
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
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


class _DeadlineSocket:
    """A connected socket whose timeout is set to the time that remains before each read and send.

    One fixed timeout bounds each socket operation, not the exchange: an answer sent a byte at a
    time would keep the call open long past its deadline.
    """

    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self._sock, self._deadline = sock, deadline

    def _arm(self) -> None:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the deadline passed")
        self._sock.settimeout(left)

    def recv_into(self, buffer, nbytes: int = 0, flags: int = 0) -> int:
        self._arm()
        return self._sock.recv_into(buffer, nbytes, flags)

    def sendall(self, data, flags: int = 0) -> None:
        self._arm()
        self._sock.sendall(data, flags)

    def makefile(self, mode: str = "rb", buffering=None, **_options):
        # As `socket.makefile` does: the reader holds a reference, so closing the connection
        # does not close the socket under an answer still being read.
        self._sock._io_refs += 1
        return io.BufferedReader(socket.SocketIO(self, "rb"))

    def _decref_socketios(self) -> None:
        self._sock._decref_socketios()

    def __getattr__(self, name: str):
        return getattr(self._sock, name)


class _DeadlineConnection(http.client.HTTPConnection):
    def __init__(self, host: str, deadline: float) -> None:
        super().__init__(host, timeout=max(0.001, deadline - time.monotonic()))
        self._deadline = deadline

    def connect(self) -> None:
        super().connect()
        self.sock = _DeadlineSocket(self.sock, self._deadline)


class _DeadlineHandler(urllib.request.HTTPHandler):
    def __init__(self, deadline: float) -> None:
        super().__init__()
        self._deadline = deadline

    def http_open(self, req):
        return self.do_open(lambda host, **_options: _DeadlineConnection(host, self._deadline), req)


def _post(request: urllib.request.Request, deadline: float) -> tuple[int, bytes]:
    """Send the lane's request with no proxy and no redirect, bounded as a whole by `deadline`.

    An HTTP error status returns with its own body, which may hold the service's refusal; a transport failure
    raises, and `TimeoutError` says the deadline passed.
    """
    # The hook module's no-redirect handler: a redirect would carry the token to another URL.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), credentials._NoRedirect(), _DeadlineHandler(deadline)
    )
    try:
        with opener.open(request, timeout=max(0.001, deadline - time.monotonic())) as response:
            return response.getcode(), response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _print(envelope: dict) -> None:
    # ASCII escapes, so a title in any script prints on a stdout of any encoding, such as a cp1252 console.
    sys.stdout.write(json.dumps(envelope) + "\n")
    sys.stdout.flush()

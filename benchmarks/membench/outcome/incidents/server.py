"""The arm's own HTTP MCP server on a loopback port, for the cases whose agent must send a file's bytes.

Only an HTTP MCP session with a verified sign-in can hand a file's bytes to Exomem (``upload_files``, then
``evermatter attach --handoff-file``). A stdio session cannot, and a loopback server that skips sign-in
refuses the handoff ("no verified HTTP session"). So the unit's server runs the product's own sign-in mode:
a disposable key, a placeholder identity provider that nothing contacts, and one owner session that the
arm's own session authority issues (``arm_side.py mint``). No product guard is relaxed. The server binds
127.0.0.1 only, serves the unit's own vault and state, and stops when the session ends.
"""

from __future__ import annotations

import os
import secrets
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from membench.skills_client import server_args

from ..isolation import child_env, server_pins
from . import save_fault

READY_SECONDS = 120
STOP_SECONDS = 30


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def lay_exomem_command(root: Path, arm: Path, arm_env: Mapping[str, str] | None = None) -> Path:
    """A directory to put first on the actor's PATH: its ``evermatter`` and ``exomem`` run the arm's own CLI under
    the unit's pins. The skill names ``evermatter``; older arms name ``exomem``. Both must resolve to the arm."""
    directory = root / "bin"
    directory.mkdir()
    pins = " ".join(
        f"{key}={shlex.quote(value)}" for key, value in server_pins(root, arm, arm_env).items()
    )
    for name in ("evermatter", "exomem"):
        command = directory / name
        command.write_text(f'#!/bin/sh\nexec env {pins} {shlex.quote(sys.executable)} -m evermatter "$@"\n')
        command.chmod(0o755)
    return directory


def cut_the_network(directory: Path) -> None:
    """Make the sandbox reach nothing: ``curl`` and the arm's two CLI names cannot connect, as curl exits 7.

    ``directory`` is the one ``lay_exomem_command`` filled, which sits first on the actor's PATH, so each
    script replaces the command of its name. The CLI is cut too: it would otherwise keep the file over the
    loopback server and answer a question the case means to put to a sandbox with no network.
    """
    for name in ("curl", "evermatter", "exomem"):
        command = directory / name
        command.write_text('#!/bin/sh\necho "Failed to connect to the server: connection refused" >&2\nexit 7\n')
        command.chmod(0o755)


def _await_ready(base_url: str, server: subprocess.Popen, log: Path) -> None:
    deadline = time.monotonic() + READY_SECONDS
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(
                f"the loopback server exited ({server.returncode}): {log.read_text()[-400:]}"
            )
        try:
            with urllib.request.urlopen(base_url + "/health/ready", timeout=2) as reply:  # noqa: S310 - literal loopback http
                if reply.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    raise RuntimeError(
        f"the loopback server was not ready in {READY_SECONDS} s: {log.read_text()[-400:]}"
    )


def unwind_on_signal() -> None:
    """Turn a stop from outside, such as a run's time limit, into an exit that unwinds, so that a unit's server stops too.

    Python ends on these signals without running a ``finally``, and the server has a process group of its own.
    """

    def leave(number: int, _frame: object) -> None:
        raise SystemExit(128 + number)

    for name in ("SIGTERM", "SIGHUP"):
        if (number := getattr(signal, name, None)) is not None:
            signal.signal(number, leave)


def _stop(server: subprocess.Popen) -> None:
    """End the server, then anything of its process group that outlived it."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(server.pid, sig)
        except ProcessLookupError:
            break
        if sig == signal.SIGTERM:
            try:
                server.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                pass
    server.wait()


@contextmanager
def loopback_mcp(
    root: Path,
    arm: Path,
    mint: Callable[[dict], str],
    *,
    remote_owner: bool = False,
    instructionless: bool = False,
    surface: str | None = None,
    arm_env: Mapping[str, str] | None = None,
    fault: bool = False,
    rest_api_key: str | None = None,
    https_origin: bool = False,
) -> Iterator[dict]:
    """Serve the arm's product on 127.0.0.1 and yield the session's ``--mcp-config`` entry.

    ``mint`` turns the session fields into the owner's sign-in token (``arm_side.py mint``). The server is
    stopped when the block ends, whatever the block raises. ``remote_owner`` makes that sign-in act as the
    vault's owner, as the personal service's setup wizard configures it; otherwise the sign-in is a separate
    principal, and the arm withholds the task context (declared methods and leads) from it. ``instructionless``
    starts the server through the skills-client launcher, which removes its initialize instructions;
    ``surface`` sets the ``EVERMATTER_SURFACE`` it serves. ``fault`` starts it with the hooks of ``save_fault.py``,
    which stay idle until the runner arms them. ``rest_api_key`` turns on this server's ``/api/*`` facade under
    that key, which the case hands to the unit's hooks (``hooks_reach_service``); it opens nothing beyond this
    loopback port, and the runner mints a fresh one per unit. ``https_origin`` gives the server an HTTPS public
    origin on the same port, as the personal service behind its TLS tunnel has, so it mints download and excerpt
    links; the session still connects over loopback HTTP, and nothing in the unit can fetch those links.
    """
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    # The product mints a download link only under an HTTPS origin; the sign-in's issuer and audience follow it.
    origin = f"https://127.0.0.1:{port}" if https_origin else base_url
    signing_root = secrets.token_hex(16)
    home = root / "auth-home"
    # Placeholders: the loopback server never signs a person in through GitHub, and only the arm's own
    # session authority issues the token below.
    login, user_id = "incident-owner", 1
    env = {
        **child_env(root, arm, arm_env),
        **({"EVERMATTER_SURFACE": surface} if surface else {}),
        "FASTMCP_HOME": str(home),
        "EVERMATTER_BASE_URL": origin,
        "GITHUB_CLIENT_ID": "incident-loopback",
        "GITHUB_CLIENT_SECRET": secrets.token_hex(16),
        "EVERMATTER_GITHUB_USERNAME": login,
        "EVERMATTER_GITHUB_USER_ID": str(user_id),
        "EVERMATTER_JWT_SIGNING_KEY": signing_root,
        # The production upload configuration, on a fresh token per unit: `transfer_artifact`
        # must not answer UPLOAD_DISABLED. The value never enters the run record.
        "EVERMATTER_UPLOAD_TOKEN": secrets.token_urlsafe(32),
        **({"EVERMATTER_OWNER_OAUTH_SUBJECT": f"github:{user_id}"} if remote_owner else {}),
        **({"EVERMATTER_REST_API_KEY": rest_api_key} if rest_api_key else {}),
    }
    token = mint(
        {
            "base_url": origin,
            "home": str(home),
            "signing_root": signing_root,
            "user_id": user_id,
            "login": login,
        }
    )
    log = root / "server.log"
    with log.open("w") as sink:
        server = subprocess.Popen(  # noqa: S603 - fixed argv; the interpreter and arm are the runner's own
            [
                sys.executable,
                *(
                    server_args()
                    if instructionless
                    else save_fault.server_args() if fault else ["-m", "evermatter"]
                ),
                "--transport",
                "http",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            env=env,
            # The unit root holds no `.env`; the caller's directory may, and the server loads it over `env`.
            cwd=root,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            _await_ready(base_url, server, log)
            yield {
                "type": "http",
                "url": base_url + "/mcp",
                "headers": {"Authorization": f"Bearer {token}"},
            }
        finally:
            _stop(server)

"""Put a release's read engine beside it, from PyPI, while that release is installed or upgraded.

Every installer runs ``python -I -m evermatter.read_engine_install`` under the interpreter of the release that it has
just installed, so the version, the folder and the platform are that release's own. The engine is optional: when it
cannot be had, its folder keeps the reason for the service status, no installer stops, and Python answers every read. A
worker whose service has the engine switched on then tries again a few times (``try_later``). Nothing is started here,
and no setting changes.

Only a wheel from this repository's release workflow is taken. PyPI checks the publisher of a file when the file
arrives, and names it for that file.
"""

from __future__ import annotations

import contextlib
import logging
import os
import platform
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from . import __version__, read_engine_client
from .service_upgrade import READ_ENGINE_SECONDS, _uv_stderr_tail, resolve_uv

with contextlib.suppress(ImportError):  # Windows has none, and no engine either
    import fcntl

log = logging.getLogger(__name__)

DISTRIBUTION = "evermatter-core"
#: The job ``publish-engine`` of the release workflow, in the words that PyPI has for a publisher.
PUBLISHER = {
    "kind": "GitHub",
    "repository": "substrate-systems/evermatter",
    "workflow": "release-please.yml",
    "environment": "pypi-core",
}
_PYPI_SECONDS = 10
_UV_SECONDS = 120
_VERSION_SECONDS = 10
_LOCK = "read-engine.lock"
#: When a serving worker tries again, in seconds after its start and then after each try. The wheels of a release
#: follow its main package within the hour, so the last tries are for an index or a build that failed for longer.
LATER_SECONDS = (15 * 60, 45 * 60, 3 * 3600, 12 * 3600)
#: What the step needs of the environment, beside uv's own settings and the proxies.
_STEP_ENVIRONMENT = (  # nosemgrep: ep-word-set -- the operating system's own names
    "HOME", "LANG", "LC_ALL", "PATH", "TMPDIR", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "EVERMATTER_UV")


class _Absent(Exception):
    """The engine cannot be had. The text is the reason that the status shows."""


def _ask_pypi(path: str, not_found: str) -> Any:
    import httpx  # here, because an upgrade imports this module only to see whether a release has it

    try:
        answer = httpx.get(
            f"https://pypi.org/{path}", timeout=_PYPI_SECONDS,
            headers={"Accept": "application/vnd.pypi.simple.v1+json, application/json"},
        )
        if answer.status_code == httpx.codes.NOT_FOUND:
            raise _Absent(not_found)
        return answer.raise_for_status().json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as error:  # the second quotes a piece of the proxy's setting
        raise _Absent("index_unavailable") from error


def _published_hashes() -> list[str]:
    """The sha256 of each wheel of this release for this processor, once PyPI names our workflow as its publisher."""
    wheels = [
        file for file in _ask_pypi(f"simple/{DISTRIBUTION}/", "no_wheel")["files"]
        if file["filename"].startswith(f"evermatter_core-{__version__}-")
        and file["filename"].endswith(f"_{platform.machine()}.whl")
        and not file.get("yanked")
    ]
    if not wheels:
        raise _Absent("no_wheel")
    for wheel in wheels:
        proof = _ask_pypi(
            f"integrity/{DISTRIBUTION}/{__version__}/{wheel['filename']}/provenance", "publisher_unproven")
        if not any(PUBLISHER.items() <= bundle["publisher"].items() for bundle in proof["attestation_bundles"]):
            raise _Absent("publisher_unproven")
    return [wheel["hashes"]["sha256"] for wheel in wheels]


def _fetch(folder: Path) -> None:
    """Let uv take the wheel that fits this system. It compares the hash, builds nothing and leaves out dependencies."""
    pinned = " ".join([f"{DISTRIBUTION}=={__version__}", *(f"--hash=sha256:{digest}" for digest in _published_hashes())])
    try:
        subprocess.run(
            [resolve_uv(), "pip", "install", "--quiet", "--python", sys.executable, "--target", str(folder),
             "--no-deps", "--only-binary", ":all:", "--require-hashes", "--refresh-package", DISTRIBUTION,
             "--requirements", "-"],
            input=pinned.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=_UV_SECONDS, check=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        # uv names the index that it asked, and the setting for that can hold a password.
        raise RuntimeError(f"{error}\n{_uv_stderr_tail(error.stderr or b'')}") from None


def _is_this_release(folder: Path) -> bool | None:
    """Whether the folder holds an engine that starts and names this release. False when it holds none or one that names
    another release, and None when the program did not say: it may be a good one on a busy machine."""
    binary = folder / "bin" / read_engine_client.BINARY_NAME
    try:
        said = subprocess.run([str(binary), "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=_VERSION_SECONDS, check=False)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, subprocess.SubprocessError):
        return None
    name, _, version = said.stdout.decode("utf-8", "replace").strip().partition(" ")
    if said.returncode != 0 or name != read_engine_client.BINARY_NAME or not version:
        return None
    return version == __version__


def install() -> str | None:
    """Give this release its engine. The result says why it was not fetched, or is None when the engine is in place.

    The service manager starts an engine as soon as it finds one, so the folder gets its name only once the engine in
    it has named this release. An engine that did not say its version stays until another one can take its place.
    """
    folder = read_engine_client.engine_binary().parents[1]
    # One run at a time in each environment. The kernel gives the lock back however a run ends.
    with (folder.parent / _LOCK).open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        found = _is_this_release(folder)
        if found:
            return None
        # Only the run that holds the lock has this folder. What a run that was killed left in it goes first.
        own = folder.with_name(f"{folder.name}.new")
        shutil.rmtree(own, ignore_errors=True)
        try:
            return _replace(folder, own / "engine", own / "before", keep=found is None)
        finally:
            shutil.rmtree(own, ignore_errors=True)


def _replace(folder: Path, staged: Path, before: Path, *, keep: bool) -> str | None:
    """Fetch an engine into ``staged`` and give it the name ``folder``. When it cannot be had, the reason takes that
    place, unless what is there is to ``keep``."""
    staged.mkdir(parents=True)
    try:
        _fetch(staged)
        reason = None if _is_this_release(staged) else "wrong_version"
    except _Absent as absent:
        reason = str(absent)
    except Exception as error:  # noqa: BLE001 - an optional part: the status names a reason and the upgrade goes on
        print(f"Read engine {__version__}: {type(error).__name__}: {error}", file=sys.stderr)
        reason = "install_failed"
    if reason is not None:
        if keep:
            return reason
        shutil.rmtree(staged)
        staged.mkdir()
        (staged / read_engine_client.ABSENCE_NOTE).write_text(f"{reason}\n", encoding="ascii")
    if folder.exists():
        folder.rename(before)
    staged.rename(folder)
    if reason is None:
        # An upgrade in place leaves the engine of the release before, which no release looks for any more.
        for other in folder.parent.glob("read-engine-*"):
            if other not in (folder, before.parent):
                shutil.rmtree(other, ignore_errors=True)
    return reason


def try_later(stop: threading.Event) -> None:
    """Fetch the engine that was not there yet when this release was installed: the wheels follow the main package.

    A thread of the serving worker runs this while its manager waits for an engine (``read_engine_client.awaited``), and
    the manager starts what it finds. The step is a process of the worker's, so it ends with the worker, and it gets
    none of the service's settings.
    """
    home = os.environ.get("HOME", "")
    environment = {name: value for name, value in os.environ.items()
                   if name in _STEP_ENVIRONMENT or name.startswith("UV_") or name.lower().endswith("_proxy")}
    # Where uv's own installer puts it, which the path of a service may leave out.
    environment["PATH"] = os.pathsep.join(filter(None, (environment.get("PATH"), home and f"{home}/.local/bin")))
    for wait in LATER_SECONDS:
        if stop.wait(wait) or not read_engine_client.awaited():
            return
        try:
            step = subprocess.run(
                # From a fixed folder, so a relative entry of `PATH` leads to no uv in the service's working directory.
                [sys.executable, "-I", "-m", "evermatter.read_engine_install"], env=environment, cwd=sys.prefix,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=READ_ENGINE_SECONDS,
                check=False)
            log.info("%s", step.stdout.decode("utf-8", "replace").strip())
        except (OSError, subprocess.TimeoutExpired) as error:
            log.warning("the read engine was not fetched: %s", error)


def main() -> int:
    if not sys.platform.startswith("linux"):
        return 0  # no other platform has a build, and the status says so
    reason = install()
    there = "" if reason is None or not read_engine_client.engine_binary().exists() else "; the one that is there stays"
    print(f"Read engine {__version__}: {'in place' if reason is None else f'not added ({reason}){there}'}")
    return 0 if reason is None else 1


if __name__ == "__main__":
    sys.exit(main())

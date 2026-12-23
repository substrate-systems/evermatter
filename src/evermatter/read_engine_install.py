"""Put a release's read engine beside it, from PyPI, while that release is installed or upgraded.

Every installer runs ``python -I -m evermatter.read_engine_install`` under the interpreter of the release that it has
just installed, so the version, the folder and the platform are that release's own. The engine is optional: when it
cannot be had, its folder keeps the reason for the service status, no installer stops, and Python answers every read.
Nothing is started here, and no setting changes.

Only a wheel from this repository's release workflow is taken. PyPI checks the publisher of a file when the file
arrives, and names it for that file.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from . import __version__, read_engine_client
from .service_upgrade import resolve_uv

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
    except (httpx.HTTPError, ValueError) as error:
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
    subprocess.run(
        [resolve_uv(), "pip", "install", "--quiet", "--python", sys.executable, "--target", str(folder), "--no-deps",
         "--only-binary", ":all:", "--require-hashes", "--refresh-package", DISTRIBUTION, "--requirements", "-"],
        input=pinned.encode(), stdout=subprocess.DEVNULL, timeout=_UV_SECONDS, check=True,
    )


def _is_this_release(folder: Path) -> bool:
    """Whether the folder holds an engine that starts and names this release."""
    binary = folder / "bin" / read_engine_client.BINARY_NAME
    try:
        said = subprocess.run([str(binary), "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=_VERSION_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return said.returncode == 0 and said.stdout.strip() == f"{read_engine_client.BINARY_NAME} {__version__}".encode()


def install() -> str | None:
    """Give this release its engine. The result says why it has none, or is None when the engine is in place.

    The service manager starts an engine as soon as it finds one, so the folder gets its name only once the engine in
    it has named this release.
    """
    folder = read_engine_client.engine_binary().parents[1]
    if _is_this_release(folder):
        return None
    staged = Path(tempfile.mkdtemp(prefix=f"{folder.name}.", dir=folder.parent))
    try:
        _fetch(staged)
        reason = None if _is_this_release(staged) else "wrong_version"
    except _Absent as absent:
        reason = str(absent)
    except Exception as error:  # noqa: BLE001 - an optional part: the status names a reason and the upgrade goes on
        print(f"Read engine {__version__}: {type(error).__name__}: {error}", file=sys.stderr)
        reason = "install_failed"
    if reason is not None:
        shutil.rmtree(staged)
        staged.mkdir()
        (staged / read_engine_client.ABSENCE_NOTE).write_text(f"{reason}\n", encoding="ascii")
    shutil.rmtree(folder, ignore_errors=True)
    staged.rename(folder)
    # An upgrade in place leaves the engine of the release before, which no release looks for any more.
    for other in folder.parent.glob("read-engine-*"):
        if other != folder:
            shutil.rmtree(other, ignore_errors=True)
    return reason


def main() -> int:
    if not sys.platform.startswith("linux"):
        return 0  # no other platform has a build, and the status says so
    reason = install()
    print(f"Read engine {__version__}: {'in place' if reason is None else f'not added ({reason})'}")
    return 0 if reason is None else 1


if __name__ == "__main__":
    sys.exit(main())

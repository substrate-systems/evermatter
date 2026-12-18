"""Where the outcome suites keep their data, and which upstream commits they run against.

One definition of each: the run root (``EVERMATTER_OUTCOME_ROOT``) and the pinned upstream
checkouts (``LOCKFILE.json``). Every suite module reads them from here.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

DEFAULT_RUN_ROOT = "/var/tmp/exomem-outcome-evals"
RUN_ROOT = Path(os.environ.get("EVERMATTER_OUTCOME_ROOT", DEFAULT_RUN_ROOT))
LOCKFILE = Path(__file__).with_name("LOCKFILE.json")


#: The disk, in GiB, that a run may still write under the run root. Most runs write well under it; the
#: margin covers the larger ones.
RUN_DISK_GIB = 1.0
#: The memory, in GiB, that a run declares: the host's default bounded run.
RUN_MEMORY_GIB = 2.0
#: How long the host's admission may take before the run starts without its verdict.
ADMIT_SECONDS = 60


def admit_disk(root: Path = RUN_ROOT, gib: float = RUN_DISK_GIB) -> None:
    """Refuse to start a run that would leave the run root's disk below the host's critical band.

    The host's own admission, ``harness resources admit --disk ROOT=GIB``, holds the bands. It also checks
    the memory that a default bounded run declares. A refusal ends the command with the host's reasons
    before the run writes anything. A host without that command has no bands, so the run starts. An unknown
    or late verdict starts the run with a warning: the bands guard a shared disk, and a missing reading is
    no evidence that it is full."""
    harness = shutil.which("harness")
    if harness is None:
        return
    argv = [harness, "resources", "admit", "--json", "--allowance", f"{RUN_MEMORY_GIB:g}"]
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            [*argv, "--disk", f"{root}={gib:g}"],
            capture_output=True,
            text=True,
            timeout=ADMIT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"disk admission gave no verdict ({error}); the run starts", file=sys.stderr)
        return
    try:
        reasons = "; ".join(json.loads(done.stdout).get("reasons") or [])
    except (ValueError, AttributeError):
        reasons = ""
    reasons = reasons or done.stderr.strip() or f"exit {done.returncode}"
    if done.returncode == 1:
        raise SystemExit(
            f"The host refused this run: {reasons}. Free disk under {root} or memory, then run it again."
        )
    if done.returncode != 0:
        print(f"disk admission is unknown ({reasons}); the run starts", file=sys.stderr)


@dataclass(frozen=True)
class Pin:
    """One upstream project, at the commit the suites were built against."""

    key: str
    directory: str
    repository: str
    commit: str
    license: str

    def checkout(self, root: Path = RUN_ROOT) -> Path:
        return root / "upstream" / self.directory


def pins() -> dict[str, Pin]:
    return {key: Pin(key=key, **entry) for key, entry in json.loads(LOCKFILE.read_text()).items()}


def pin(key: str) -> Pin:
    return pins()[key]


def sha256_of(path: Path) -> str:
    """The SHA-256 of a file; a database of hundreds of megabytes is read in blocks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def head_of(checkout: Path) -> str | None:
    """The commit a checkout is at, or None when ``checkout`` is not a Git checkout."""
    done = subprocess.run(  # noqa: S603 - fixed argv
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], capture_output=True, text=True
    )
    return done.stdout.strip() if done.returncode == 0 else None


def edited_files(checkout: Path) -> list[str]:
    """The tracked files of a Git checkout that differ from its commit (untracked files do not count)."""
    return subprocess.run(  # noqa: S603 - fixed argv
        ["git", "-C", str(checkout), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()


def edited_fix(checkout: Path, edited: list[str]) -> str:
    return (
        f"{checkout} has {len(edited)} edited tracked file(s), so it is not the pinned code. "
        f"Run `git -C {checkout} checkout -- .`, then `membench outcome fetch`."
    )


def wrong_commit_fix(upstream: Pin, checkout: Path, head: str) -> str:
    return (
        f"{checkout} is at {head}, not the pinned {upstream.commit}. "
        f"Run `git -C {checkout} checkout --detach {upstream.commit}` "
        "(or move the directory aside), then `membench outcome fetch`."
    )


def require_pinned_checkout(key: str, root: Path = RUN_ROOT, *, unedited: bool = False) -> Path:
    """The upstream checkout, refused unless it sits at its pinned commit.

    ``unedited`` also refuses local changes to tracked files: a decision run must play the pinned code.
    """
    upstream = pin(key)
    checkout = upstream.checkout(root)
    head = head_of(checkout)
    if head is None:
        raise SystemExit(f"no {key} checkout at {checkout}. Run `membench outcome fetch`.")
    if head != upstream.commit:
        raise SystemExit(wrong_commit_fix(upstream, checkout, head))
    if unedited and (edited := edited_files(checkout)):
        raise SystemExit(edited_fix(checkout, edited))
    return checkout

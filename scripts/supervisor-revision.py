#!/usr/bin/env python3
"""Read a venv's supervisor revision, and order two release versions, for `upgrade.sh --unattended`.

Run it under the interpreter of the venv it reads. Use isolated mode for the launcher receipt so the
operator's environment cannot change the package readback. The modules are read as files, never run.

    supervisor-revision.py digest            print a digest of the supervisor and operator modules
    supervisor-revision.py newer A B         exit 0 when release A is newer than release B, 1 when not

Any other failure exits 2 with its reason on stderr, so a caller never reads an error as "not newer".
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sys
from pathlib import Path

#: The modules the supervisor and its operator run from the launcher venv: the supervisor, its ingress, the
#: operator, the local listener the supervisor serves, and the lifecycle ids it passes to workers. Not a complete
#: set of what the supervisor loads: a digest over that would change on nearly every release, which is a
#: launcher refresh per upgrade. A fix outside these reaches a host through `upgrade.sh --refresh-launcher`.
SUPERVISOR_MODULES = (
    "service_manager.py",
    "service_ingress.py",
    "service_upgrade.py",
    "local_ingress.py",
    "artifact_lifecycle.py",
)
# Older installations made no stop-reservation claim, or had no read door. Their digest keeps the prior module set. The
# read door's ingress, its routes and headers and its supervisor run in the launcher, and only the door itself in the
# serving release. So a repair of how served replies are compared reaches a host with the launcher alone. The manager
# decides the read engine's defaults for the worker and the door when it starts.
OPTIONAL_SUPERVISOR_MODULES = (
    "managed_stop.py",
    "read_door.py",
    "read_door_ingress.py",
    "read_door_supervisor.py",
    "read_engine_defaults.py",
    "read_engine_supervisor.py",
)
#: The leading numeric release of a version, such as `0.214.0`. A field format, not a reading of free text.
_RELEASE = re.compile(r"\d+(?:\.\d+)*")


def fail(message: str) -> SystemExit:
    print(f"supervisor-revision: {message}", file=sys.stderr)
    return SystemExit(2)


def package_directory() -> Path:
    """The directory this interpreter imports the package from, found without importing it."""
    # Run as a script, sys.path[0] is this script's directory; the interpreter's own path decides.
    if sys.path and Path(sys.path[0]).resolve() == Path(__file__).resolve().parent:
        sys.path.pop(0)
    # An older launcher venv holds the package under its old name; the newer name wins in a venv with both. The D5 removal review drops `exomem`.
    spec = next((found for found in map(importlib.util.find_spec, ("evermatter", "exomem")) if found), None)
    locations = list(spec.submodule_search_locations or []) if spec else []
    if len(locations) != 1:
        raise fail("the package is not importable from this interpreter, or resolves to several directories")
    return Path(locations[0])


def digest() -> str:
    root = package_directory()
    hasher = hashlib.sha256()
    for name in (*SUPERVISOR_MODULES, *OPTIONAL_SUPERVISOR_MODULES):
        try:
            content = (root / name).read_bytes()
        except FileNotFoundError as error:
            if name in OPTIONAL_SUPERVISOR_MODULES:
                continue
            raise fail(f"cannot read {name}: {error}") from error
        except OSError as error:
            raise fail(f"cannot read {name}: {error}") from error
        hasher.update(f"{name}\0{len(content)}\0".encode())
        hasher.update(content)
    return hasher.hexdigest()


def release(text: str) -> tuple[int, ...]:
    match = _RELEASE.match(text.strip())
    if match is None:
        raise fail(f"not a release version: {text!r}")
    return tuple(int(part) for part in match.group(0).split("."))


def main(argv: list[str]) -> int:
    if argv == ["digest"]:
        print(digest())
        return 0
    if len(argv) == 3 and argv[0] == "newer":
        # Trailing zeros carry no order: 1.2 and 1.2.0 are the same release.
        first, second = release(argv[1]), release(argv[2])
        width = max(len(first), len(second))
        pad = lambda parts: parts + (0,) * (width - len(parts))  # noqa: E731
        return 0 if pad(first) > pad(second) else 1
    raise fail("usage: digest | newer A B")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

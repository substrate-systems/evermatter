"""A program that is started by name comes from PATH, never from the folder a process runs in."""

from __future__ import annotations

import os
from collections.abc import MutableMapping


def leave_out_working_directory(
    environ: MutableMapping[str, str] | None = None, platform: str | None = None
) -> None:
    """Tell Windows to leave the working directory out of program lookup.

    Python reads this variable from 3.12. A value that is already set is the
    operator's, and child processes inherit the variable.
    The client hooks and the scripts that run without this package set it themselves.
    """
    if (platform or os.name) == "nt":
        target = os.environ if environ is None else environ
        target.setdefault("NoDefaultCurrentDirectoryInExePath", "1")

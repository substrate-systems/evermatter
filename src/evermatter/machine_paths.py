"""Where the machine-local product directories live, and the one decision that names them.

Machine-local state sits in directories named for the product: the state home (the state root,
the Linux logs and the Linux and Windows import journals), the POSIX mode config directory and
the macOS import journals. Machines created before the rename carry the old name (`exomem`); the
new name is `evermatter` (OpenSpec change `rename-stored-identifiers-to-evermatter`, design D6).
`evermatter move-state` (`state_move.py`) renames every location and leaves a link at each old
path, so a stale service pin, an older release or an old hook still reaches the same data.

The name is decided once per machine, by `name_for`, and every location derives from that one
answer. A location never resolves on its own: a reader or writer that creates a directory under
the decided name can never flip the decision for the others. The decision is anchored on the
state home:

1. the new name, when the new state home is a real directory, or the old state home is a link
   to it while it is not itself a link back to the old one (a machine that moved, or a fresh
   machine that has run) — the link back is what `move-state --undo` leaves at the new path;
2. else the old name, when the old state home or any other old location exists (a machine that
   has not moved, including one whose state root is pinned elsewhere and has no state home);
3. else the new name (a fresh machine).

An explicit setting (`EVERMATTER_STATE_ROOT`, `EVERMATTER_CONFIG_PATH`) wins over all of this in its
caller and never reaches here. The Windows machine-wide directory (mode config, logs and the
standalone custody root) keeps its name until the installer moves it (task 5.4), so it has its own
constant.

Three scripts cannot import this module and mirror the decision: the hooks under `_hooks/`,
`scripts/_service-common.sh` (`exomem_state_home`) and `scripts/_service-common.ps1`
(`Get-ExomemStateHome`). `tests/test_state_move.py` keeps them in step.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

NAME = "evermatter"
#: The directory name of every machine created before the rename. Task 7.1 of the OpenSpec change
#: reviews it, with the links that `move-state` leaves, after a review of their use.
LEGACY_NAME = "exomem"
#: The Windows machine-wide directory under %PROGRAMDATA%. It holds the mode config, the logs and
#: the standalone custody root, which the LocalSystem service and every account's CLI share, so it
#: keeps its name until the elevated installer moves it for all of them in one step (task 5.4), on
#: its own decision anchored on %PROGRAMDATA% — never on one account's state home.
WINDOWS_MACHINE_DIR = "exomem"

CONFIG_FILE = "config.json"
#: The import journal folders. On macOS each sits in the application support directory, which the
#: installer owns as well, so each is moved on its own; elsewhere they sit inside the state home.
LOCAL_IMPORT_JOURNALS = "local-imports"
CLOUD_IMPORT_CHECKPOINTS = "cloud-imports"
JOURNAL_FOLDERS = (LOCAL_IMPORT_JOURNALS, CLOUD_IMPORT_CHECKPOINTS)


def system() -> str:
    """`windows`, `macos` or `linux`: the layout this machine uses. Tests replace it to plan another layout."""
    if os.name == "nt":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def state_base() -> Path:
    """The directory that holds the state home under either name."""
    if system() == "windows":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        return Path(local) if local else Path.home() / "AppData" / "Local"
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    return Path(xdg) if xdg else Path.home() / ".local" / "state"


def state_home(name: str) -> Path:
    """The directory that holds the state root (`state/`) and, on Linux and Windows, the logs and import journals."""
    return state_base() / name


def config_dir(name: str, home: Path | None = None) -> Path:
    """The directory of the per-machine mode config file under the product name."""
    if system() == "windows":
        # Imported here: `mode` imports this module, and only Windows needs its fallback chain.
        from .mode import windows_machine_wide_root

        return windows_machine_wide_root() / WINDOWS_MACHINE_DIR
    return (home or Path.home()) / f".{name}"


def journal_home(name: str) -> Path:
    """The directory that holds the import journal folders under the product name.

    The same places `platformdirs.user_state_dir(name)` names in the pinned release, composed here so
    the script mirrors can compute them and a platformdirs upgrade cannot move the journals.
    """
    return _journal_home(name, Path.home(), state_base())


def _journal_home(name: str, home: Path, base: Path) -> Path:
    layout = system()
    if layout == "windows":
        return base / name / name  # platformdirs adds the application name twice on Windows
    if layout == "macos" and not os.environ.get("XDG_STATE_HOME", "").strip():
        return home / "Library" / "Application Support" / name
    return base / name


def is_link(path: Path) -> bool:
    """Whether `path` is a symbolic link or, on Windows, a directory junction. It never follows the path."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return junction is not None and getattr(info, "st_reparse_tag", None) == junction


def links_to(link: Path, target: Path) -> bool:
    """Whether `link` is a link that resolves to where `target` resolves."""
    return is_link(link) and os.path.realpath(link) == os.path.realpath(target)


def links_through(path: Path, waypoint: Path) -> bool:
    """Whether following `path`'s own links reaches the `waypoint` path itself, not merely where it resolves.

    `links_to` compares resolutions, which cannot tell a forward link at `waypoint` apart from a reverse
    link at `path` when both end at the same data; this literal walk can. `waypoint` counts as reached
    the moment a link's target names it, wherever `waypoint` itself leads.
    """
    waypoint, seen, current = Path(os.path.normpath(waypoint)), set(), path
    while is_link(current):
        if current in seen:
            return False  # a cycle has no resolution to compare
        seen.add(current)
        target = os.readlink(current)
        # On Windows a junction's substitute name comes back with a \\?\ (or \\?\UNC\) prefix.
        if target.startswith("\\\\?\\UNC\\"):
            target = "\\\\" + target[len("\\\\?\\UNC\\"):]
        elif target.startswith("\\\\?\\"):
            target = target[len("\\\\?\\"):]
        current = Path(os.path.normpath(current.parent / target))
        if current == waypoint:
            return True
    return False


def _is_real_directory(path: Path) -> bool:
    return os.path.isdir(path) and not is_link(path)


def _old_locations(base: Path, home: Path | None) -> list[Path]:
    """The old locations outside the old state home that only an unmoved machine holds."""
    if home is None:
        return []  # with no home there is nowhere to look for the config file or the macOS journals
    if system() == "windows":
        return []  # the journals sit inside the state home; the machine-wide directory is the installer's to move (task 5.4), not this command's
    old_home = base / LEGACY_NAME
    journals = [_journal_home(LEGACY_NAME, home, base) / folder for folder in JOURNAL_FOLDERS]
    return [config_dir(LEGACY_NAME, home) / CONFIG_FILE, *(path for path in journals if not path.is_relative_to(old_home))]


def name_for(base: Path, home: Path | None) -> str:
    """The product name every location on this machine uses (the module docstring gives the rule).

    `home` may be None when no home directory resolves: the state-home decision still runs, and the
    locations that only a home can name count as absent.
    """
    new, old = base / NAME, base / LEGACY_NAME
    if _is_real_directory(new) or (os.path.isdir(new) and links_to(old, new) and not links_through(new, old)):
        return NAME
    if os.path.lexists(old) or any(os.path.lexists(path) for path in _old_locations(base, home)):
        return LEGACY_NAME
    return NAME


def name() -> str:
    """The product name this machine's locations use, decided from the process's state home."""
    try:
        home: Path | None = Path.home()
    except RuntimeError:
        home = None  # the decision still runs: an explicit state base exists without a home
    return name_for(state_base(), home)


def resolved_state_home() -> Path:
    return state_home(name())


def resolved_config_file() -> Path:
    return config_dir(name()) / CONFIG_FILE


def resolved_journal_folder(folder: str) -> Path:
    return journal_home(name()) / folder

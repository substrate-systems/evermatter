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
standalone custody root) takes its own decision anchored on %PROGRAMDATA%, because the LocalSystem
service and every account's CLI share it (task 5.4).

Three scripts cannot import this module and mirror the decision: the hooks under `_hooks/`,
`scripts/_service-common.sh` (`evermatter_state_home`) and `scripts/_service-common.ps1`
(`Get-EvermatterStateHome`). `tests/test_state_move.py` keeps them in step.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import install_names

NAME = "evermatter"
#: The directory name of every machine created before the rename. Task 7.1 of the OpenSpec change
#: reviews it, with the links that `move-state` leaves, after a review of their use.
LEGACY_NAME = "exomem"
CONFIG_FILE = "config.json"
#: The import journal folders. On macOS each sits in the application support directory, which the
#: installer owns as well, so each is moved on its own; elsewhere they sit inside the state home.
LOCAL_IMPORT_JOURNALS = install_names.LOCAL_IMPORT_JOURNALS
CLOUD_IMPORT_CHECKPOINTS = install_names.CLOUD_IMPORT_CHECKPOINTS
JOURNAL_FOLDERS = install_names.JOURNAL_FOLDERS


def system() -> str:
    """`windows`, `macos` or `linux`: the layout this machine uses. Tests replace it to plan another layout."""
    if os.name == "nt":
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def installer() -> install_names.PosixInstall | None:
    """The POSIX installer's decided unit, configuration root and default service root.

    Windows registers its service machine-wide rather than under one account's POSIX-style unit
    path, so it has no PosixInstall and this returns None there.
    """
    layout = system()
    if layout == "windows":
        return None
    platform = "Darwin" if layout == "macos" else "Linux"
    return install_names.current_posix_install(platform, Path.home(), os.environ)


def windows_machine_dir() -> Path:
    """The machine-wide Windows directory under %PROGRAMDATA% under its own decision."""
    # Imported here: `mode` imports this module, and only Windows needs its fallback chain.
    from .mode import windows_machine_wide_root

    return install_names.windows_machine_dir(windows_machine_wide_root())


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
        return windows_machine_dir()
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


is_link = install_names.is_link
links_to = install_names.links_to
links_through = install_names.links_through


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

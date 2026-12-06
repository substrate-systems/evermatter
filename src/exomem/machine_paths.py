"""Where the machine-local product directories live, and the one rule that picks their name.

Machine-local state sits in directories named for the product: the state directory, the mode
config file and the import journals. Machines created before the rename carry the old name
(`exomem`); the new name is `evermatter` (OpenSpec change `rename-stored-identifiers-to-evermatter`,
design D6). The explicit command `evermatter move-state` (`state_move.py`) renames each location.
Until a machine runs it, every reader and writer falls back to the old path, so a machine that
never runs the command keeps working.

This module is the only place that holds either directory name and composes these layouts. A
location resolves by one rule, `resolve`: the new path when it exists, else the old path when it
exists, else the new path. A fresh machine therefore starts on the new name, a machine that has
not moved stays on the old one, and a machine that moved reads the new one. An explicit setting
(`EXOMEM_STATE_ROOT`, `EXOMEM_CONFIG_PATH`) wins over all of this in its caller and never reaches here.

Two scripts cannot import this module and carry a mirror of the rule: the hooks under `_hooks/`
(pinned by `tests/test_windows_machine_wide_root.py`) and `scripts/_service-common.sh`
(`exomem_state_home`).
"""

from __future__ import annotations

import os
from pathlib import Path

NAME = "evermatter"
#: The directory name of every machine created before the rename. Task 7.1 of the OpenSpec change
#: removes it, with its fallback, after a review of its use.
LEGACY_NAME = "exomem"

CONFIG_FILE = "config.json"
#: The folders under the journal home. Each is moved and resolved on its own, because on macOS the
#: journal home is the application support directory, which the installer owns as well.
LOCAL_IMPORT_JOURNALS = "local-imports"
CLOUD_IMPORT_CHECKPOINTS = "cloud-imports"
JOURNAL_FOLDERS = (LOCAL_IMPORT_JOURNALS, CLOUD_IMPORT_CHECKPOINTS)


def state_home(name: str) -> Path:
    """The directory that holds the state root (`state/`) and, on Linux, the logs and import journals."""
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local) if local else Path.home() / "AppData" / "Local"
    else:
        xdg = os.environ.get("XDG_STATE_HOME", "").strip()
        base = Path(xdg) if xdg else Path.home() / ".local" / "state"
    return base / name


def config_file(name: str) -> Path:
    """The per-machine mode config file under the product name."""
    if os.name == "nt":
        # Imported here: `mode` imports this module, and only Windows needs its fallback chain.
        from .mode import windows_machine_wide_root

        return windows_machine_wide_root() / name / CONFIG_FILE
    return Path.home() / f".{name}" / CONFIG_FILE


def journal_home(name: str) -> Path:
    """The user state directory that holds the import journals (the state home itself on Linux)."""
    # Lazy: `state_paths` imports this module on every start, and only the import journals need platformdirs.
    from platformdirs import user_state_dir

    return Path(user_state_dir(name))


def resolve(new: Path, old: Path) -> Path:
    """The new path when it exists, else the old path when it exists, else the new path.

    A symlink, even a dangling one, counts as present, so the rule never steps around a link
    that the operator placed.
    """
    if os.path.lexists(new):
        return new
    if os.path.lexists(old):
        return old
    return new


def resolved_state_home() -> Path:
    return resolve(state_home(NAME), state_home(LEGACY_NAME))


def resolve_under(base: Path) -> Path:
    """The state home under a base that the caller fixes, such as the account's own home."""
    return resolve(base / NAME, base / LEGACY_NAME)


def resolved_config_file() -> Path:
    return resolve(config_file(NAME), config_file(LEGACY_NAME))


def resolved_journal_folder(folder: str) -> Path:
    """One folder under the journal home, resolved on its own (see `JOURNAL_FOLDERS`)."""
    return resolve(journal_home(NAME) / folder, journal_home(LEGACY_NAME) / folder)

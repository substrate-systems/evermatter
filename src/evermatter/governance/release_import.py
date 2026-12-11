"""The destination's release-import state family: per-transfer keys and the outcome record of each transfer ID.

The destination half of a directed release (the recipient key, the import and its idempotent answer) is built on this
family. This module only names and places the family, so the vault's state registry and its backup cover it.
"""

from __future__ import annotations

from pathlib import Path

from .. import private_state, reserved_paths


def state_dir(vault_root: Path) -> Path:
    """The destination's release-import state family, created owner-only."""
    return private_state.store(Path(vault_root), reserved_paths.RELEASE_IMPORT_DIRNAME)

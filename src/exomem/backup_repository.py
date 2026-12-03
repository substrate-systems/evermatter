"""Check restic's local repository boundary without loading the app."""

import json
import os
import sys
from pathlib import Path, PureWindowsPath


def require_external_repository(vault: Path, repository: str) -> Path | None:
    if repository.startswith("local:"):
        local = repository.removeprefix("local:")
    elif ":" not in repository or repository.startswith(("../", "..\\", "/", "\\")) or (
        PureWindowsPath(repository).is_absolute()
    ):
        # Restic accepts these implicit local paths. A different colon prefix
        # selects a remote backend or is rejected by restic as ambiguous.
        local = repository
    else:
        return None
    # Match Restic's lexical path cleanup before resolving symlinks.
    resolved = Path(os.path.abspath(local)).resolve()
    if resolved.is_relative_to(vault.resolve()):
        raise ValueError("the local repository must be outside the vault")
    return resolved


def stage_config(config: Path, vault: Path, staged: Path) -> int:
    """Give the installed worker the same settings the preflight checked."""
    try:
        vault = vault.resolve()
        if staged.resolve().is_relative_to(vault):
            return 1
        with config.open(encoding="utf-8") as handle:
            opened = Path(f"/proc/self/fd/{handle.fileno()}").resolve()
            if opened.is_relative_to(vault):
                return 1
            entry = json.load(handle)["vaults"][str(vault)]
        repository = entry["repository"]
        if not isinstance(repository, str) or not repository.strip():
            return 1
        resolved = require_external_repository(vault, repository)
        if resolved is not None:
            entry["repository"] = f"local:{resolved}"
        descriptor = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({"vaults": {str(vault): entry}}, handle)
    except (OSError, ValueError, TypeError, KeyError):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(stage_config(*map(Path, sys.argv[1:])))

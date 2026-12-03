"""Check restic's local repository boundary without loading the app."""

import json
import os
import sys
from pathlib import Path, PureWindowsPath


def require_external_repository(vault: Path, repository: str) -> None:
    if repository.startswith("local:"):
        local = repository.removeprefix("local:")
    elif ":" not in repository or repository.startswith(("../", "..\\", "/", "\\")) or (
        PureWindowsPath(repository).is_absolute()
    ):
        # Restic accepts these implicit local paths. A different colon prefix
        # selects a remote backend or is rejected by restic as ambiguous.
        local = repository
    else:
        return
    # Restic joins the repository and config with Go's lexical path cleanup.
    # Resolve symlinks after that cleanup so the guard checks the same path.
    if not local or Path(os.path.abspath(local)).resolve().is_relative_to(vault.resolve()):
        raise ValueError("the local repository must be outside the vault")


def main(config: Path, vault: Path) -> int:
    try:
        payload = json.loads(config.read_text(encoding="utf-8"))
        repository = payload["vaults"][str(vault.resolve())]["repository"]
        if not isinstance(repository, str) or not repository.strip():
            return 1
        require_external_repository(vault, repository)
    except (OSError, ValueError, TypeError, KeyError):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))

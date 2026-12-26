"""Check placement from the installed pre-reservation interpreter before it opens state."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

if os.name == "nt":  # program lookup leaves out the working directory
    os.environ.setdefault("NoDefaultCurrentDirectoryInExePath", "1")


# Release boundary: this file runs only under interpreters older than the stop protocol, which have no evermatter package; the D5 removal review flips it.
def placement() -> tuple[str, str, str]:
    from exomem.vault import resolve_vault

    from exomem import env_compat, state_paths

    env_compat.refuse_process_conflicts()
    vault = resolve_vault().resolve()
    state = state_paths.state_store_root().resolve()
    hosted = state_paths._hosted_state_root_for(state_paths.vault_state_dir(vault))
    return str(vault), str(state), str(hosted) if hosted is not None else ""


def _hand_settings_to_the_release_prefix() -> None:
    # Every release this file runs under reads EXOMEM_ names, and some delete EVERMATTER_ ones on import, so the launcher's EVERMATTER_ settings move first.
    for name in [name for name in os.environ if name.startswith("EVERMATTER_")]:
        os.environ["EXOMEM_" + name[len("EVERMATTER_") :]] = os.environ.pop(name)


def _read_settings_like_the_worker() -> None:
    # The worker is an HTTP server, so this proof reads the file the worker will read. A release without the module
    # always reads it.
    try:
        from exomem import folder_settings
    except ImportError:
        return
    folder_settings.serve_http()


def require_placement(expected: tuple[str, str, str]) -> None:
    if placement() != expected:
        raise ValueError("legacy worker uses a different vault or state directory")


def main(argv: list[str]) -> int:
    _hand_settings_to_the_release_prefix()
    from exomem import env_compat

    if not argv:
        from exomem.dotenv_guard import working_directory_dotenv

        from exomem import cloud_cell

        _read_settings_like_the_worker()
        inherited = placement()
        if not cloud_cell.cloud_mode_enabled():
            path = working_directory_dotenv()
            if path is not None:
                env_compat.load_dotenv(dotenv_path=path, override=True)
        require_placement(inherited)
        print(json.dumps(inherited[:2]))
        return 0

    hosted = os.environ.get("EXOMEM_HOSTED_STATE_ROOT", "").strip()
    expected = os.environ["EXOMEM_VAULT_PATH"], os.environ["EXOMEM_STATE_ROOT"], str(Path(hosted)) if hosted else ""
    require_placement(expected)
    if argv[0] == "maintain":
        from exomem.__main__ import main as maintain

        return maintain(argv)
    if argv[0] != "worker":
        raise ValueError("the legacy placement bootstrap requires a worker or migrator")

    from exomem.dotenv_guard import dotenv_load_guard

    load_dotenv = env_compat.load_dotenv

    def checked_dotenv(dotenv_path=None, **kwargs):
        # The released server passes the `.env` its own guard accepted. Load only a file the shared guard accepts.
        path = None if dotenv_path is None else dotenv_load_guard(Path(dotenv_path))
        loaded = False if path is None else load_dotenv(dotenv_path=path, **kwargs)
        require_placement(expected)
        os.environ["EXOMEM_VAULT_PATH"], os.environ["EXOMEM_STATE_ROOT"] = expected[:2]
        return loaded

    # The released server imports this callable and runs it before state admission.
    env_compat.load_dotenv = checked_dotenv
    from exomem.service_manager import main as worker

    return worker(argv)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

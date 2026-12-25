"""Set a single KEY=VALUE line in .env, idempotently.

A tiny helper for flipping non-secret feature flags (e.g. EVERMATTER_VIDEO_SCENE_FRAMES)
without hand-editing .env. Replaces the line in place if the setting already exists
under any of its names, otherwise appends it on a clean line. The line is written as
`EVERMATTER_X`, and an `EXOMEM_X` or `KB_MCP_X` line for the same setting is removed.
Restart the service to load the change.

    uv run --no-sync python scripts/set-env.py EVERMATTER_VIDEO_SCENE_FRAMES 1

For generated secrets use the dedicated helpers (set-rest-key.py,
set-upload-token.py) instead — this one writes the literal value you pass.
"""

from __future__ import annotations

import argparse
import re
from io import StringIO
from pathlib import Path

from dotenv import dotenv_values

from evermatter import env_compat
from evermatter.remote_setup_wizard import patch_env

ENV = Path(__file__).resolve().parents[1] / ".env"
_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("key", help="env var name, e.g. EVERMATTER_VIDEO_SCENE_FRAMES")
    ap.add_argument("value", help="value to set, e.g. 1")
    args = ap.parse_args()

    key = args.key.strip()
    if not _KEY_RE.match(key):
        raise SystemExit(f"refusing: {key!r} is not a valid env-var name (A-Z, 0-9, _).")
    value = args.value.strip()

    text = ENV.read_text(encoding="utf-8") if ENV.exists() else ""
    held = dotenv_values(stream=StringIO(text), interpolate=False)
    present = any(held.get(name) is not None for name in env_compat.names_for(key))
    ENV.write_text(patch_env(text, {key: value}), encoding="utf-8")
    action = "updated" if present else "set"

    try:
        ENV.chmod(0o600)
    except OSError:
        pass

    print(f"{action} {env_compat.emitted_name(key)}={value}  (restart the service to load it)")


if __name__ == "__main__":
    main()

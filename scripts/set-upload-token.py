"""Generate EVERMATTER_UPLOAD_TOKEN and write it into .env (idempotent).

The /upload endpoint is OFF (returns 503) until this token is set — it's the
sole credential for out-of-band binary uploads. Run once:

    uv run python scripts/set-upload-token.py

Re-run with --force to rotate the token (replaces the existing line). The line is
written as `EVERMATTER_UPLOAD_TOKEN`; an `EXOMEM_UPLOAD_TOKEN` line is replaced by it.
"""

from __future__ import annotations

import argparse
import secrets
from pathlib import Path

from evermatter import env_compat
from evermatter.remote_setup_wizard import set_one

ENV = Path(__file__).resolve().parents[1] / ".env"
KEY = "EVERMATTER_UPLOAD_TOKEN"  # set_one writes this name and drops the same setting under an earlier prefix


def _is_set() -> bool:
    return bool(env_compat.dotenv_settings(ENV)[0].get(KEY, "").strip())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="rotate even if already set")
    args = ap.parse_args()

    written = env_compat.emitted_name(KEY)
    if _is_set() and not args.force:
        print(f"{written} already set; pass --force to rotate. No change made.")
        return

    token = secrets.token_hex(32)  # 256-bit, hex
    set_one(ENV, KEY, token)

    print(f"set {written}={token[:6]}...{token[-4:]}  (restart the service to load it)")


if __name__ == "__main__":
    main()

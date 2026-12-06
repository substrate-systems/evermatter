"""Build the semantic-index seed that an arm's working copy starts from.

``prepare`` lays an arm's semantic index from a frozen seed and refuses one that does not match the frozen
vault under this checkout (``reach.check_embedding_seed``). A seed goes stale when the vault snapshot changes,
or when this checkout's chunker or embedding model changes. ``build`` copies the frozen vault into a scratch
root, lays the earlier seed when there is one, embeds again every passage that no longer matches, tops the
index up with the indexer's own incremental pass, checks it as ``prepare`` will, and writes the new seed.
Without an earlier seed it embeds the whole vault. The scratch root goes when the build ends.
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Mapping
from pathlib import Path

from epistemic.journeys.f27_replay import refuse_unsafe_out_dir

from . import state


def build(
    root: Path,
    inputs: Mapping[str, str],
    out: Path,
    *,
    earlier: Path | None,
    arm_env: Mapping[str, str] | None,
    keep: bool = False,
) -> dict:
    """Write a seed for ``inputs``'s frozen vault to ``out``, working under ``root``; both must not exist yet.

    ``root`` goes when the build ends, so ``out`` must lie outside it.
    """
    for path in (root, out):
        if path.exists():
            raise SystemExit(
                f"{path} exists; a seed build starts from nothing and a seed is immutable"
            )
    if out.resolve().is_relative_to(root.resolve()):
        raise SystemExit(
            f"{out} lies inside {root}, which the build deletes; choose an --out outside it"
        )
    refuse_unsafe_out_dir(root)
    started = time.monotonic()
    work = root / "work"
    work.mkdir(parents=True)
    try:
        shutil.copytree(inputs["vault"], work / "vault", copy_function=shutil.copy2)
        from recall_parity import reach

        digest = reach.snapshot_digest(work / "vault")
        if digest != inputs["snapshot_sha256"]:
            raise SystemExit(
                f"the vault copy's digest is {digest}, not the frozen snapshot's {inputs['snapshot_sha256']}"
            )
        built = state.side(
            work,
            "build-seed",
            str(work / "vault"),
            str(earlier or ""),
            str(out),
            arm_env=arm_env,
        )
    finally:
        # The scratch root is a full vault copy: it goes whether the build succeeds or fails, unless kept.
        if not keep:
            shutil.rmtree(root)
    return {
        "snapshot_sha256": digest,
        "earlier": str(earlier) if earlier else None,
        "out": str(out),
        **built,
        "seconds": round(time.monotonic() - started, 1),
    }

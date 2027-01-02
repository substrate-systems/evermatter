"""One fixture process's isolated state: every product location points inside one scratch root.

The product reads these variables as it runs, and some of its state would otherwise land in the
operator's home, in the live service's watched state root, or in the real query log. A fixture
child process calls `isolate` once, before it imports the product, then exits with its state.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Mirrors the autouse isolation in tests/conftest.py: no model loads, no background threads and no
# watcher. The scoreboard compares reads, so none of them may change what a read serves. The product's
# warm-up is not switched off: recall serves its lanes only after it, so `serve.Door.warm` runs it.
_SWITCHED_OFF = (
    "EMBEDDINGS", "RELEVANCE_CHECK", "RANKING_CONFIG", "MEDIA_EXTRACTION", "CLIP", "FILE_WATCHER",
    "MODE_WATCH", "ORIGINAL_FIXITY",
)
# What a server keeps resident of the vault's pages. A page read that finds neither says that its citations are
# unavailable and shows its links as they are stored.
_RESIDENT = ("CORPUS_CACHE", "RESOLVER_WARM")
# The oracle's two rankings. `lexical` serves with the encoder off: fast, deterministic, no model on disk,
# and what CI runs. `production` leaves the encoder on, so recall and search rank as the served product
# does; it needs the encoder's runtime and its cached artefact, and it never downloads either.
LEXICAL, PRODUCTION = "lexical", "production"
PROFILES = (LEXICAL, PRODUCTION)
_AMBIENT = (
    "MODE", "QUIET_MODE", "DEVICE", "GPU_MIN_FREE_GB", "PRELOAD_MODELS", "PRELOAD_RERANKER", "RELEASE_GPU_WHEN_IDLE",
    "MODEL_OFFLINE", "OWNER_OAUTH_SUBJECT", "ACTIVATION_PACKET", "SEMANTIC_SEGMENTS", "VIDEO_SCENE_FRAMES",
)


@dataclass(frozen=True)
class Locations:
    """Where this process's product state lives, so a recorder can watch exactly those places."""

    root: Path
    home: Path
    state_root: Path
    log_dir: Path
    ledger_dir: Path


def locations(root: Path, state_root: Path | None = None) -> Locations:
    """Where ``isolate`` points the product, without changing anything."""
    return Locations(root, root / "home", state_root or root / "state", root / "logs", root / "ledger")


def isolate(
    root: Path, state_root: Path | None = None, profile: str = LEXICAL, *, resident: bool = True,
) -> Locations:
    """Point every product location at ``root`` and fix the switches that keep a read deterministic.

    ``state_root`` names an existing state root for a run on a copy of a real store; a public run keeps
    its own, so the process never reaches the operator's. ``profile`` picks the ranking (see PROFILES).
    ``resident`` keeps the pages in memory as a server does. The save oracle goes without: its saves read the files
    instead, so no background warm-up can decide what one answers.
    """
    if profile not in PROFILES:
        raise ValueError(f"profile must be one of {', '.join(PROFILES)}")
    # The model cache is read before HOME moves: an isolated HOME would hide the artefact that production needs.
    model_cache_dir = _model_cache_dir() if profile == PRODUCTION else None
    root.mkdir(parents=True, exist_ok=True)
    places = {
        name: root / name for name in ("home", "xdg-state", "xdg-data", "xdg-cache", "xdg-config", "xdg-run",
                                       "state", "logs", "ledger", "leases")
    }
    for path in places.values():
        path.mkdir(exist_ok=True, mode=0o700)
    settings = {
        "HOME": places["home"], "XDG_STATE_HOME": places["xdg-state"], "XDG_DATA_HOME": places["xdg-data"],
        "XDG_CACHE_HOME": places["xdg-cache"], "XDG_CONFIG_HOME": places["xdg-config"],
        "XDG_RUNTIME_DIR": places["xdg-run"], "EVERMATTER_STATE_ROOT": state_root or places["state"],
        "EVERMATTER_LOG_DIR": places["logs"], "EVERMATTER_CALL_LEDGER_DIR": places["ledger"],
        "EVERMATTER_WRITER_LEASE_STATE_DIR": places["leases"],
        "EVERMATTER_CONFIG_PATH": root / "no-such-config.json",
        "CLAUDE_CONFIG_DIR": root / "no-such-claude", "CODEX_HOME": root / "no-such-codex",
    }
    os.environ.update({name: str(path) for name, path in settings.items()})
    # The journals are compared as intents, so an ambient opt-out (the test suite sets one) must not silence them.
    for name in ("WARMUP", "QUERY_LOG", *_RESIDENT):
        os.environ.pop(f"EVERMATTER_DISABLE_{name}", None)
    off = [name for name in _SWITCHED_OFF if profile == LEXICAL or name != "EMBEDDINGS"]
    off += () if resident else _RESIDENT
    os.environ.update({f"EVERMATTER_DISABLE_{name}": "1" for name in off})
    if profile == PRODUCTION:
        # An ambient lexical switch must not decide the ranking; the load stays offline and in the real cache.
        os.environ.pop("EVERMATTER_DISABLE_EMBEDDINGS", None)
        os.environ.update({"HF_HUB_OFFLINE": "1", "HF_HUB_CACHE": str(model_cache_dir)})
    # The warm of the due-state runs inline here, and the daily ownership rotation never starts.
    # Background upkeep runs unless it is switched off, and its notes would say how far each of two servers had come.
    os.environ.update({
        "EVERMATTER_SYNC_DUE_STATE_WARM": "1", "EVERMATTER_OWNERSHIP_ROTATION_DAILY": "0", "EVERMATTER_DREAMER": "off",
    })
    for name in _AMBIENT:
        os.environ.pop(f"EVERMATTER_{name}", None)
    return locations(root, state_root)


def _model_cache_dir() -> Path:
    """The operator's model cache, which the product resolves from HF_HUB_CACHE, HF_HOME or HOME."""
    from evermatter import model_cache

    return model_cache.hub_dir()


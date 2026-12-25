"""Where model weights live locally, and whether a load may skip the network.

Torch-free and network-free by construction: everything here is a directory
check or a keyword-argument decision, so `status` and `doctor` can consult it
without importing a runtime or risking a download.

Why it exists: `sentence-transformers` and `hf_hub_download` revalidate a repo's
files against the hub on every load, even when the snapshot is already on disk.
For bge-base that is ~30 HTTP round trips, and because the model loads lazily it
is paid *inside* whichever user request happens to arrive first — making the
first write after a restart depend on network reachability for files that never
left the disk.

The policy is offline-first, never offline-only. When the snapshot is resident we
ask for it by name alone (`local_files_only=True`); when it is not resident, or
when that attempt fails for any reason at all, we fall back to the ordinary
networked load. A first-run user with an empty cache still downloads, a partial
snapshot still repairs itself, and a runtime that does not accept the keyword
still loads — the fallback covers all three without needing to tell them apart.

A model name means the hub model or its cached snapshot. The libraries read a name as
a local path when that path exists in the working directory, so every load asks
`require_hub_name` first. The diarizer worker loads this file by its path into another
interpreter: keep it to the standard library.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")

#: Opt out of offline-first loading (``0``/``false``/``no``/``off``). Set this if you
#: deliberately want every load to revalidate against the hub — a weight-file swap
#: upstream is then picked up on the next load, at the cost of putting the network
#: back on the request path.
OFFLINE_ENV = "EVERMATTER_MODEL_OFFLINE"

#: huggingface_hub's own global offline switch. Honoured here so a load stays offline
#: even with a cold cache: the operator has said the network is not to be used, and a
#: hopeful fallback would just fail slowly instead of failing fast.
HF_OFFLINE_ENV = "HF_HUB_OFFLINE"

#: sentence-transformers resolves an unqualified model name under its own org, and the
#: hub cache records the *resolved* id. `clip-ViT-B-32` therefore lands in
#: `models--sentence-transformers--clip-ViT-B-32`.
_IMPLICIT_ORG = "sentence-transformers"


class ModelFilesUnavailable(RuntimeError):
    """A model file the load needs is neither resident nor fetchable."""


#: The second remedy of a refused name, in a lane that also loads folders.
OWN_FOLDER_REMEDY = (
    "Only if that folder is your own, because its files can run code: "
    "give the model setting the full path of the folder with the model's name"
)


class ModelNameShadowed(ModelFilesUnavailable):
    """The working directory holds an entry with the model's name."""


def is_path(model_name: str, *, windows: bool = os.name == "nt") -> bool:
    """Whether the operator wrote a path: an absolute one, or one that starts as a relative path."""
    if model_name.startswith(("./", "../", "~")):
        return True
    if windows:
        # A drive without a root (`C:model`) is relative to that drive's working directory.
        return model_name.startswith((".\\", "..\\")) or bool(PureWindowsPath(model_name).root)
    return model_name.startswith("/")


def require_hub_name(model_name: str, *, folder_loads: bool = True) -> str:
    """Return `model_name`, or refuse a hub name that also exists in the working directory.

    Call this before any library gets a model name. Nothing inside the entry is read, and
    the answer is never kept: a process in another folder loads the hub model.
    `folder_loads` is False for a model that only the hub serves, so no path is offered.
    """
    if is_path(model_name):
        return model_name
    # sentence-transformers looks a bare name up a second time under its own org.
    names = [model_name] if "/" in model_name else [model_name, f"{_IMPLICIT_ORG}/{model_name}"]
    for name in names:
        if os.path.exists(name):
            own = f". {OWN_FOLDER_REMEDY}" if folder_loads else ""
            raise ModelNameShadowed(
                f"the model {model_name!r} is not loaded: the folder this process runs in holds "
                f"an entry with the model's name ({name}); start the process from another folder"
                f"{own}"
            )
    return model_name


def resolved_name(model_name: str) -> str:
    """`require_hub_name`, with a path made absolute for a load that runs in another folder."""
    require_hub_name(model_name)
    if is_path(model_name):
        return os.path.abspath(os.path.expanduser(model_name))
    return model_name


def require_library_classes(snapshot: Path) -> Path:
    """Return `snapshot`, or refuse one whose files name module classes of its own.

    A cached snapshot handed over as a path is still a hub model, so it keeps the hub
    model's trust: only the library's own module classes.
    """
    references: list[str] = []
    try:
        modules = snapshot / "modules.json"
        if not modules.is_file():
            return snapshot  # the library then builds its own modules, and no router
        references += [entry["type"] for entry in json.loads(modules.read_text("utf-8"))]
        # A router module names the classes of its routes in a file of its own, or in the older one.
        for name in ("router_config.json", "config.json"):
            for config in snapshot.rglob(name):
                references += json.loads(config.read_text("utf-8")).get("types", {}).values()
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise ModelFilesUnavailable(f"the snapshot's module list is unreadable: {error}") from error
    for reference in references:
        if not str(reference).startswith("sentence_transformers."):
            raise ModelFilesUnavailable(
                f"the snapshot names the module class {reference!r}, which is not the library's"
            )
    return snapshot


def _truthy(value: str | None) -> bool:
    """Shared truthiness convention (mirrors `mode._truthy`)."""
    return bool(value) and value.strip().lower() not in {"", "0", "false", "no", "off"}


def hub_dir() -> Path:
    """The local HuggingFace hub cache directory (honors HF_HUB_CACHE / HF_HOME).

    Directory resolution only — never touches the network.
    """
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def snapshot_dirname(model_name: str) -> str:
    """The hub-cache directory name a model's snapshots live under."""
    qualified = model_name if "/" in model_name else f"{_IMPLICIT_ORG}/{model_name}"
    return "models--" + qualified.replace("/", "--")


def snapshot_populated(hub: Path, dirname: str) -> bool:
    """True if `dirname`'s snapshot dir exists under `hub` and is non-empty.

    A pure directory check, so a caller can gate model-loading work on it WITHOUT
    risking a download — which is what lets `doctor` report residency while keeping
    its "never fetches anything" guarantee.
    """
    snapshots = hub / dirname / "snapshots"
    try:
        return snapshots.is_dir() and any(snapshots.iterdir())
    except OSError:
        return False


def is_cached(model_name: str, hub: Path | None = None) -> bool:
    """True if `model_name`'s weights are already resident in the local hub cache."""
    return snapshot_populated(hub or hub_dir(), snapshot_dirname(model_name))


def snapshot_path(model_name: str, hub: Path | None = None) -> Path | None:
    """Return the cached `main` snapshot path when its ref resolves locally.

    Sentence Transformers' ONNX loader lists repository files when it receives a
    Hub ID. A local snapshot path lets a complete cached ONNX model load without
    that network lookup.
    """
    root = (hub or hub_dir()) / snapshot_dirname(model_name)
    snapshots = root / "snapshots"
    try:
        revision = (root / "refs" / "main").read_text(encoding="ascii").strip()
    except OSError:
        return None
    if not revision:
        return None
    candidate = snapshots / revision
    return candidate if candidate.is_dir() else None


def absolute_cache() -> dict[str, str]:
    """The hub's relative cache settings made absolute, for a load that runs in another folder."""
    found = {}
    for name in ("HF_HOME", "HF_HUB_CACHE"):
        # The hub client expands a value itself, so `$HOME/hf` is absolute.
        value = os.path.expandvars(os.path.expanduser(os.environ.get(name) or ""))
        if value and not os.path.isabs(value):
            found[name] = os.path.abspath(value)
    return found


def offline_enabled() -> bool:
    """Whether offline-first loading is switched on at all. Default: yes."""
    override = os.environ.get(OFFLINE_ENV)
    if override is not None and override.strip() != "":
        return _truthy(override)
    return True


def should_load_offline(model_name: str) -> bool:
    """Whether the next load of `model_name` may skip the hub entirely."""
    if _truthy(os.environ.get(HF_OFFLINE_ENV)):
        return True
    return offline_enabled() and is_cached(model_name)


def load_offline_first(model_name: str, loader: Callable[..., T]) -> T:
    """Load `model_name` from the local cache when it is resident, else normally.

    `loader` is called with ``local_files_only=True`` for the offline attempt and
    with no arguments at all for the networked one — so a runtime that has never
    heard of the keyword raises `TypeError` on the first call and is served
    correctly by the second, with no version probing.
    """
    if not should_load_offline(model_name):
        return loader()
    try:
        return loader(local_files_only=True)
    except Exception as e:  # noqa: BLE001 — any offline failure is a reason to go online
        # Routine during a first-ever population: the snapshot dir exists as soon as
        # the FIRST file lands, so later files in the same repo see a "cached" model
        # and miss locally. Cheap (no network) and self-correcting, hence info.
        log.info("%s not fully resolvable offline (%s); using hub access", model_name, e)
        return loader()

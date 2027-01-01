"""A planted working-days vault, made once and laid into every unit that asks for it.

A continuity case plants hundreds of pages of other work before its own steps, and every unit of the same seed would
plant the same pages again through the product's writers. This module keeps the result of one planting as plain vault
files under the runner's own cache directory, keyed by what decides those files, and copies them into a unit's vault. The template is made through the same writers as a direct planting.

The copy is the vault's files only, never the writers' state. The distractors' truth is their files: the unit builds its
own indexes from them (``build_indexes``) and keeps its own state, so nothing a template made can leak from one unit to
the next. A template that is missing, unreadable, or whose files no longer match their recorded digests is made again;
anything that goes wrong in getting one is reported and the caller plants directly.

What the copy leaves out is what the writers record only in state: the media jobs of the screenshot Sources, the heat
events of the writes (the product folds files it finds without them in as external edits) and the held-upload and
lease records. ``continuity_probe.py --no-template`` plants directly, to compare a unit with and without the template.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

if os.name == "nt":
    from filelock import FileLock
else:
    import fcntl

#: How long a Windows runner waits for another runner's template before it plants directly.
WINDOWS_LOCK_SECONDS = 900

#: The id line of a collection manifest, by its current and its earlier name: the product draws a new id for the plan
#: list of every new vault.
_MANIFEST_ID = re.compile(rb"(?m)^((?:evermatter|exomem)_id:) [0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$")

#: Off only for the control run that compares a unit's stages with and without the template.
ENABLED = True
MANIFEST = "manifest.json"
FOLDER = "exomem-membench/distractor-templates"


class Unusable(Exception):
    """A template that could not be had: the reason the caller plants directly."""


def home() -> Path:
    """The runner's own cache directory: never the product's state root, which is a live service's."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / FOLDER


def product_revision(arm: Path) -> str | None:
    """The commit of the arm's product code, or None when ``src`` holds a change that no commit names."""

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(arm), *args], capture_output=True, text=True, check=True
        )
        return done.stdout.strip()

    try:
        return None if git("status", "--porcelain", "--", "src") else git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return None  # a checkout that git cannot read names no revision


def snapshot(vault: Path) -> dict[str, str]:
    """Each file of the vault, by its path from the vault root, with its SHA-256."""
    return {
        str(path.relative_to(vault)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(vault.rglob("*"))
        if path.is_file()
    }


def scaffold(vault: Path) -> dict[str, str]:
    """``snapshot`` with the id of each collection manifest left out, so that two fresh vaults of one arm are equal.

    Everything else still counts: a collection that a unit seeded is a file more, and a manifest that a unit changed
    has other bytes beside its id.
    """
    files = snapshot(vault)
    for path in vault.rglob("_collection.md"):
        if path.is_file():
            files[str(path.relative_to(vault))] = hashlib.sha256(
                _MANIFEST_ID.sub(rb"\1", path.read_bytes(), count=1)
            ).hexdigest()
    return files


def files_digest(*paths: Path) -> str:
    """One SHA-256 over the bytes of these files: the part of a template's key that the runner's own code decides."""
    return _digest(
        {str(path.name): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    )


def _digest(files: Mapping[str, str]) -> str:
    return hashlib.sha256(json.dumps(sorted(files.items())).encode()).hexdigest()


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    """One maker per template: a second runner that wants it waits for the first and then reads it."""
    if os.name == "nt":
        # Windows has no flock. A bounded wait ends in filelock's Timeout, which `lay` turns into a direct planting,
        # also where the cache folder refuses the lock file.
        with FileLock(str(path), timeout=WINDOWS_LOCK_SECONDS):
            yield
        return
    # Elsewhere the lock stays the flock on a file that is never removed, which earlier runners also take.
    with path.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _verified(folder: Path, key: str) -> dict | None:
    """The template's manifest when every file it lists is there with its recorded bytes, else None."""
    try:
        manifest = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        vault = folder / "vault"
        intact = manifest["key"] == key and all(
            hashlib.sha256((vault / name).read_bytes()).hexdigest() == digest
            for name, digest in manifest["files"].items()
        )
        return manifest if intact and manifest["digest"] == _digest(manifest["files"]) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _make(
    base: Path,
    folder: Path,
    key: str,
    parts: Mapping,
    make_vault: Callable[[Path], Path],
    plant: Callable[[Path, Path], None],
) -> dict:
    """Plant once in a scratch root of its own, keep the files the planting wrote, and move them into place."""
    scratch = base / f"{key}.making-{uuid.uuid4().hex}"
    scratch.mkdir()
    try:
        started = time.monotonic()
        vault = make_vault(scratch)
        baseline, bare = snapshot(vault), scaffold(vault)
        plant(scratch, vault)
        finished = time.time()
        after = snapshot(vault)
        # What the writers added or changed in the scaffold: the pages, their companions and the indexes that list them.
        files = {name: digest for name, digest in after.items() if baseline.get(name) != digest}
        manifest = {
            "key": key,
            "parts": parts,
            "baseline": bare,
            "files": files,
            "digest": _digest(files),
            "finished_at": finished,
            "build_seconds": round(time.monotonic() - started, 1),
        }
        for leftover in scratch.iterdir():
            if leftover.name != "vault":
                shutil.rmtree(leftover, ignore_errors=True)
        (scratch / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        shutil.rmtree(folder, ignore_errors=True)
        scratch.rename(folder)
        return manifest
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _prune(base: Path, day: str | None) -> None:
    """Remove the templates of days before yesterday: their key holds their day, so no later run can reuse them.

    Yesterday's stay, because a run that began before midnight may still be copying one.
    """
    if not day:
        return
    cutoff = (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()
    for folder in base.iterdir():
        if not folder.is_dir() or ".making-" in folder.name:
            continue
        try:
            made_on = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))["parts"]["day"]
        except (OSError, ValueError, KeyError, TypeError):
            continue  # not a finished template of this module: leave it
        if made_on < cutoff:
            shutil.rmtree(folder, ignore_errors=True)
            (base / f"{folder.name}.lock").unlink(missing_ok=True)


def lay(
    parts: Mapping,
    vault: Path,
    make_vault: Callable[[Path], Path],
    plant: Callable[[Path, Path], None],
) -> dict:
    """Lay the template ``parts`` name into ``vault``, making it first when there is none; the record of what happened.

    ``parts`` is everything that decides the template's files (the generator's seed and count, the day, the product
    revision, the writers' own code); the record's ``state`` is ``reused`` or ``built``, or ``direct`` with a ``reason``
    when the caller must plant the pages itself. ``make_vault(root)`` lays a fresh scaffold into a scratch root and
    ``plant(root, vault)`` plants the pages there through the writers.
    """
    if not ENABLED:
        return {"state": "direct", "reason": "templates are off"}
    key = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:20]
    try:
        base = home()
        base.mkdir(parents=True, exist_ok=True)
        acquired = time.monotonic()
        with _locked(base / f"{key}.lock"):
            manifest, state = _verified(base / key, key), "reused"
            if manifest is None:
                manifest, state = _make(base, base / key, key, parts, make_vault, plant), "built"
        acquired = round(time.monotonic() - acquired, 1)
        if state == "built":
            _prune(base, parts.get("day"))
    except Exception as error:  # noqa: BLE001 - fail open: a template that cannot be had is a direct planting, said so
        return {"state": "direct", "reason": f"{type(error).__name__}: {error}"[:300]}
    if scaffold(vault) != manifest["baseline"]:
        # The unit seeded something of its own first: the template's indexes and logs were built on a bare scaffold.
        return {
            "state": "direct",
            "reason": "the unit vault holds more than the scaffold the template was made on",
        }
    started = time.monotonic()
    # Vault files only, never the template's state: the distractors' truth is their files, and each unit's state rebuilds.
    # The pages' ages are their distance back from the moment of planting: move them to this unit's moment.
    shift = time.time() - manifest["finished_at"]
    source = base / key / "vault"
    for name in manifest["files"]:
        target = vault / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / name, target)
        stat = target.stat()
        os.utime(target, (stat.st_atime + shift, stat.st_mtime + shift))
    return {
        "key": key,
        "digest": manifest["digest"],
        "state": state,
        "files": len(manifest["files"]),
        # What this unit waited for the template (its making, or another runner's), and what the making itself took.
        "acquire_seconds": acquired,
        "template_make_seconds": manifest["build_seconds"],
        "lay_seconds": round(time.monotonic() - started, 2),
        "parts": manifest["parts"],
    }

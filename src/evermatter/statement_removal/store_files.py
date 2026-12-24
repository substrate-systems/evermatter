"""Cut the files that stand beside the record store: archived row files and rows from before an import.

The number of the cut file is saved before the file is written, so that a run which was cut off knows its own work.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .. import record_history, records, registry_history, vault
from ..collection_store import conversion
from ..collection_store.writer import CollectionWriter
from . import store_text
from .marks import changed_since, path_key
from .progress import Progress
from .store_marks import ArchivedFile, KeptVersion, Marked, of_kind
from .store_text import Group
from .wordings import REMOVED

_VALUES = ("prior", "values")


def waits(writer: CollectionWriter, cid: str, marked: Marked) -> bool:
    """Whether the archive cannot be cut yet: until a conversion ends, it compares the archive with the memory's files."""
    return bool(of_kind(marked, ArchivedFile)) and conversion.record(writer.connection, cid) is not None


def check(writer: CollectionWriter, cid: str, marked: Marked) -> None:
    for place, marks in of_kind(marked, ArchivedFile):
        _cut_archived(_archived(writer, cid, place), marks)
    for (item, version), groups in _kept(marked).items():
        _cut_kept(writer, cid, item, _read_kept(writer, cid, item, version), groups)


def cut(writer: CollectionWriter, cid: str, marked: Marked, planned: dict[str, Any], progress: Progress) -> dict[str, list[str]]:
    """Cut every marked file once; ``planned`` is this collection's part of ``progress``. Returns the places by kind."""
    done: dict[str, list[str]] = {"archived row files cut": [], "earlier row files cut": []}
    if not waits(writer, cid, marked):
        for place, marks in of_kind(marked, ArchivedFile):
            _write_archived(writer, cid, place, marks, planned, progress)
            done["archived row files cut"].append(f"{place.transaction}:{place.path}")
    for (item, version), groups in _kept(marked).items():
        name = path_key(f"kept:{item}:{version}")
        raw = _read_kept(writer, cid, item, version)
        if _sha(raw) != planned.get(name):
            left = _cut_kept(writer, cid, item, raw, groups)
            progress.record(planned, **{name: _sha(left)})
            path = f"{record_history.history_dir(cid, item)}/{version}.json"
            vault.batch_atomic_write([vault.PlannedWrite(
                path=writer.root / path, content=left.decode(), expected_hash=_sha(raw))], vault_root=writer.root,
                post_commit_fanout=False)
        done["earlier row files cut"].append(f"{item}:{version}")
    return done


def texts(writer: CollectionWriter, cid: str) -> dict[str, str]:
    """The text of every such file, by the place that a report names."""
    found = {}
    folder = conversion.archive_folder(writer.root, cid, 0).parent
    for listed in sorted(folder.glob("*/manifest.json")):
        for entry in json.loads(listed.read_bytes())["files"]:
            file = listed.parent / "files" / entry["path"]
            found[f"collection {cid} archived file {listed.parent.name}:{path_key(entry['path'])[:12]}"] = (
                file.read_text("utf-8", errors="replace"))
    for file in sorted((writer.root / record_history.history_root() / cid).glob("*/*.json")):
        found[f"collection {cid} earlier row file {path_key(file.parent.name)[:12]}:{file.stem}"] = json.dumps(
            [json.loads(file.read_bytes()).get(name) for name in ("why", "prior", "binding")], ensure_ascii=False)
    return found


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# --- the archive of a conversion --------------------------------------------------------------------------------


def _listed(folder: Path, path: str) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        manifest = json.loads((folder / conversion._MANIFEST).read_bytes())
    except (OSError, ValueError):
        raise changed_since() from None
    entry = next((entry for entry in manifest["files"] if entry["path"] == path), None)
    if entry is None:
        raise changed_since()
    return manifest, entry


def _archived(writer: CollectionWriter, cid: str, place: ArchivedFile) -> bytes:
    folder = conversion.archive_folder(writer.root, cid, place.transaction)
    # Only a path that the archive's own list holds is opened, so no mark can lead out of the archive.
    _manifest, entry = _listed(folder, place.path)
    try:
        raw = (folder / "files" / place.path).read_bytes()
    except OSError:
        raise changed_since() from None
    if _sha(raw) != entry["sha256"]:
        raise changed_since()
    return raw


def _cut_archived(raw: bytes, marks: Sequence[Any]) -> bytes:
    return store_text.cut_document(store_text.readable(raw), marks).encode()


def _write_archived(writer: CollectionWriter, cid: str, place: ArchivedFile, marks: Sequence[Any],
                    planned: dict[str, Any], progress: Progress) -> None:
    folder = conversion.archive_folder(writer.root, cid, place.transaction)
    manifest, entry = _listed(folder, place.path)
    file = folder / "files" / place.path
    name = path_key(f"archive:{place.transaction}:{place.path}")
    if name not in planned or not file.is_file() or _sha(file.read_bytes()) != planned[name]:
        left = _cut_archived(_archived(writer, cid, place), marks)
        progress.record(planned, **{name: _sha(left)})
        conversion._durable(file, left)
    if entry["sha256"] != planned[name]:
        entry["sha256"] = planned[name]
        conversion._durable(folder / conversion._MANIFEST, json.dumps(manifest, indent=1, sort_keys=True).encode())


# --- the rows from before an import -----------------------------------------------------------------------------


def _kept(marked: Marked) -> dict[tuple[str, str], list[Group]]:
    found: dict[tuple[str, str], list[Group]] = {}
    for place, marks in of_kind(marked, KeptVersion):
        found.setdefault((place.item, place.version), []).append((place.path, marks))
    return found


def _read_kept(writer: CollectionWriter, cid: str, item: str, version: str) -> bytes:
    if registry_history.VERSION_RE.match(version) is None:
        raise changed_since()
    text = registry_history.read_kept(writer.root, record_history.history_dir(cid, item), f"{version}.json")
    if text is None:
        raise changed_since()
    return text.encode()


def _cut_kept(writer: CollectionWriter, cid: str, item: str, raw: bytes, groups: Sequence[Group]) -> bytes:
    manifest = writer._collection(cid)[1]
    entry = json.loads(raw)
    left, _ = store_text.applied(entry, None, groups, lambda path: path[:2] != _VALUES or store_text.holds_text(
        manifest.schema.fields, path[2:]))
    if any(path == ("why",) for path, _marks in groups):
        left["why"] = REMOVED
    prior = left["prior"]
    prior["payload_hash"] = records._payload_hash(manifest, item, prior["values"], prior["body"])
    return (json.dumps(left, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()

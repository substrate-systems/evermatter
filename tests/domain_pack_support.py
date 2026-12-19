"""Shared set-up for the domain pack tests: the reading-list fixture, packs edited in a folder, and a store thread.

A collection store's reads and writes run on the store's own thread, which a request reaches through the command
pipeline. ``in_store`` runs a pack operation inside that pipeline the way a request does, so a test exercises the
real store-mode paths. Pack commands get this routing with the MCP surface (task 6.1), so a test does it by hand.
"""

from __future__ import annotations

import io
import json
import time
import zipfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any, TypeVar

import pytest
from test_collection_store_service import OWNER, store_meta

from evermatter import commands, writer_lease
from evermatter.collection_store import connection, schema
from evermatter.governance.principal import request_scope

FIXTURES = Path(__file__).parent / "pack_fixtures/reading-list"
T = TypeVar("T")
#: A valid summary-store manifest: the request must look like a store create, or the pipeline binds no store for the work.
STORE_ROUTING_MANIFEST = (
    "---\ntype: collection\ntitle: Routing\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\n"
    "lifecycle: active\nstorage: {strategy: sqlite, source: Items, format_version: 1}\n"
    "item_schema:\n  natural_key: [key]\n  fields:\n    key: {type: string, required: true}\n---\n"
)


def files_of(version: str = "v1") -> dict[str, bytes]:
    root = FIXTURES / version
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def edited(files: dict[str, bytes], name: str, old: str, new: str) -> dict[str, bytes]:
    text = files[name].decode()
    assert old in text, f"{old!r} is not in {name}"
    return {**files, name: text.replace(old, new, 1).encode()}


def write_folder(tmp_path: Path, files: dict[str, bytes], name: str = "pack") -> dict[str, str]:
    """Write ``files`` as a pack folder outside the vault and return the CLI source that names it."""
    folder = tmp_path / name
    for relative, content in files.items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return {"path": str(folder)}


def zipped(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for relative, content in files.items():
            archive.writestr(relative, content)
    return buffer.getvalue()


def in_store(service: Any, work: Callable[[], T]) -> T:
    """Run ``work`` inside the record command's pipeline, the thread that owns the collection store."""
    command = next(item for item in commands.product_commands_for("mcp") if item.name == "record_memory")
    produced: list[T] = []

    def leaf(_vault_root: Path, **_arguments: Any) -> dict[str, bool]:
        produced.append(work())
        return {"ok": True}

    with request_scope(OWNER):
        # A write-shaped call opens the mutation that a create inside ``work`` needs; the replaced leaf ignores the arguments.
        writer_lease.invoke_command(replace(command, leaf=leaf), service.root, action="create",
                                    manifest_path="Knowledge Base/Records/Routing/_collection.md",
                                    manifest_text=STORE_ROUTING_MANIFEST, why="pack test")
    return produced[0]


def rendered(service: Any, *pages: str) -> None:
    """Wait until the store has rendered each collection page: a create writes its page a moment after it answers."""
    deadline = time.monotonic() + 30
    while not all((service.root / page).exists() for page in pages):
        assert time.monotonic() < deadline, f"the store did not render {[page for page in pages if not (service.root / page).exists()]}"
        time.sleep(0.1)


def replica_published(service: Any) -> bool:
    meta = store_meta(service.root)
    head = json.loads(meta.get(schema.META_PUBLISHED_REPLICA_HEAD) or "null")
    return (schema.META_PENDING_REPLICA_PUBLICATION not in meta and head is not None
            and str(head["commit_seq"]) == meta[schema.META_COMMIT_SEQ])


def wait_steady(done: Callable[[], bool]) -> None:
    deadline, steady = time.monotonic() + 90, 0
    while steady < 3 and time.monotonic() < deadline:
        steady = steady + 1 if done() else 0
        time.sleep(0.5)


def wait_for_files_at_rest(service: Any) -> None:
    """Wait until the setup's last write has its pages and its replica, for a test that compares the vault's files.

    Not for every test: the store publishes a replica once a minute at most, so a test that writes after this wait
    pays for the next one at its end.
    """
    def at_rest() -> bool:
        with closing(connection.open_reader(connection.store_path(service.root))) as reader:
            pending = reader.execute("SELECT 1 FROM projection_state WHERE state='pending' LIMIT 1").fetchone()
        return pending is None and replica_published(service)

    wait_steady(at_rest)


@pytest.fixture(autouse=True)
def settled(request):
    """After a test, wait until the store has published its last write; a service stop that races it fails the teardown."""
    if "service" not in request.fixturenames:
        yield
        return
    service = request.getfixturevalue("service")
    yield
    wait_steady(lambda: replica_published(service))

"""Readings in a store-mode vault: the image's Source page lives in the store, and every write hops to its thread."""

from __future__ import annotations

import hashlib
import sys

import pytest
import test_vault_store_importer as importer_suite
from test_media_readings import MISREAD, _label, _runtime  # noqa: F401
from test_vault_store_media import sidecar_of, store_thread, stored_sidecar  # noqa: F401
from test_vault_store_projector import NOTES

from evermatter import commands, media_jobs, media_readings, media_worker
from evermatter.find import find
from evermatter.vault import parse_frontmatter
from evermatter.vault_store import importer

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the store's offline-owner lease is Linux-only")

coordinator_url = importer_suite.coordinator_url
vault = importer_suite.vault
stored = importer_suite.stored

LABEL = f"{NOTES}/label.png"


def test_server_and_client_readings_round_trip_through_the_store(stored, store_thread) -> None:  # noqa: F811
    pytest.importorskip("PIL.Image")
    data = _label()
    (stored / LABEL).write_bytes(data)
    importer.Importer(stored, run=store_thread.run).import_paths([LABEL])
    jobs = media_jobs.MediaJobStore(stored)
    job = jobs.claim_next()
    assert job is not None and job.binary_path == stored / LABEL
    worker = media_worker.MediaWorker(stored, execution_mode="process")
    worker._process(job)
    worker._drain_parent_results()
    page = stored_sidecar(stored, LABEL).decode("utf-8")
    block = media_readings.read(page, parse_frontmatter(page)[0])
    [server] = block.batches
    words = media_readings.server_words_in_text(page, block, server.sha256) or []
    assert server.kind == "server" and "lanturn" in [word.text for word in words]

    read = commands.op_process_media(
        stored, path=LABEL, operation="attach-readings", binary_sha256=hashlib.sha256(data).hexdigest(),
        binary_size=len(data), engine="example-vision-model", reader="client",
        readings=[{"region": MISREAD, "text": "lantern", "alternatives": ["lanterns"]}],
    )
    assert read["base_text_narrowed"] is True
    assert [hit.path for hit in find(stored, query="lantern", mode="keyword")] == [sidecar_of(LABEL)]
    assert find(stored, query="lanturn", mode="keyword") == []
    retracted = commands.op_process_media(
        stored, path=LABEL, operation="attach-readings", binary_sha256=hashlib.sha256(data).hexdigest(),
        binary_size=len(data), engine="owner", reader="person", retract=["c1"],
    )

    assert retracted["readings"] == [{"id": "c2", "revises": "c1", "retracted": True}]
    shown = commands.op_read_memory(stored, path=sidecar_of(LABEL), include_raw=True)
    held = media_readings.read(shown["content"], shown["frontmatter"])
    assert held is not None and [unit.id for _batch, unit in held.units()] == ["c1", "c2"]
    assert shown["content"].encode("utf-8") == stored_sidecar(stored, LABEL)
    plain = commands.op_read_memory(stored, path=sidecar_of(LABEL))
    assert "include_raw" in plain["readings_note"] and media_readings.HEADING not in plain["body"]
    assert [hit.path for hit in find(stored, query="lanturn", mode="keyword")] == [sidecar_of(LABEL)]
    assert find(stored, query="lantern", mode="keyword") == [], "a retracted reading leaves search"

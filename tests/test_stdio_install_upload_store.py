"""A stdio server whose memory lives in the store takes a file, unless another process runs that store.

A store-mode vault takes a commit only in the process that runs its store. So the bytes must reach that process, and a
server beside it refuses the save before it issues an upload.
"""

from __future__ import annotations

import asyncio

import pytest
import test_vault_store_read_write as read_write
from _local_install import environment, kept_bytes, stdio_client
from _upload_block import Sandbox
from test_local_install_upload import PDF, PICTURE, needs_shell
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - a fixture that `vault` takes
)
from test_stdio_install_upload import _issue, _save_two_files
from test_vault_store_migration import vault  # noqa: F401 - a fixture that `stored` takes

from evermatter import private_state, upload_handoff
from evermatter.vault_store import mode

stored = read_write.stored


@needs_shell
@pytest.mark.timeout(600)
def test_a_real_stdio_server_keeps_files_in_a_store_mode_memory(stored, tmp_path):
    assert mode.store_mode_for_reads(stored)
    picture, document = tmp_path / "receipt photo.png", tmp_path / "voucher.pdf"
    picture.write_bytes(PICTURE)
    document.write_bytes(PDF)

    asyncio.run(_save_two_files(environment(tmp_path), Sandbox(tmp_path), picture, document))

    assert kept_bytes(stored, PICTURE) and kept_bytes(stored, PDF)


async def _beside_a_serving_process(tmp_path) -> tuple[dict, dict]:
    """The same save in the process that runs the store, and then in a second one."""
    arguments = {"title": "Invented voucher", "source_kind": "document", "upload": {"path": "/work/voucher.pdf"}}
    beside = environment(tmp_path, EVERMATTER_WRITER_LEASE_REPLICA_ID="beside",
                         EVERMATTER_WRITER_LEASE_PREFERRED="0")
    beside["EVERMATTER_WRITER_LEASE_STATE_DIR"] = str(tmp_path / "lease-beside")
    async with stdio_client(environment(tmp_path)) as serving:
        own = await _issue(serving, "save_source", arguments)
        async with stdio_client(beside) as second:
            return own, await _issue(second, "save_source", arguments)


@pytest.mark.timeout(600)
def test_a_server_beside_the_one_that_runs_the_store_issues_no_upload(stored, tmp_path):
    own, beside = asyncio.run(_beside_a_serving_process(tmp_path))

    assert not own["is_error"] and own["send"]["ticket"], own["text"]
    assert "ticket" not in beside["text"] and "send" not in beside, beside["text"]
    assert "WRITER_LEASE_REQUIRED" in beside["text"] and "Nothing was saved" in beside["text"], beside["text"]
    tickets = list(private_state.store(stored, upload_handoff.STORE_DIRNAME).glob("*.json"))
    assert len(tickets) == 1, "only the serving process issued one"

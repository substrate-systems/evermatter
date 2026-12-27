"""Cell search through the worker's control link and the engine's normal frame, compared with MCP."""

import asyncio
import json
import random
import sqlite3
import time
from contextlib import closing

import numpy as np
import pytest
from cell_parity import cell
from test_read_page_parity import (  # noqa: F401
    INSIGHTS, built_engine, coordinator_url, engine, release, runtime_dir, save, vault_root,
)
from test_recall_parity import seed
from test_search_parity import engine_search, python_search, settled
from test_vector_search_parity import (  # noqa: F401
    WORDS, compared, embedded, owners_searches, pages,
)

from evermatter import (
    access, embedding_index, embeddings, index_paths, kbdir, read_engine_query, read_engine_search_state, recall_migration,
)

pytestmark = [pytest.mark.timeout(500), pytest.mark.parametrize("engine", [512 << 20], indirect=True)]


async def prepare(client, root, texts):
    await asyncio.to_thread(seed, root, texts)
    await settled(root, list(texts))
    await embedded(root)
    await python_search(client, {"query": "kelp"})
    await embedded(root)
    assert embeddings.get_embedding_index(root).resident_matrix() is None


@pytest.mark.parametrize("size", [1, 7, 64])
def test_cell_search_draws(vault_root, engine, owners_searches, monkeypatch, size):  # noqa: F811
    async def scenario(client, reader, log):
        rng = random.Random(size)
        texts = {path: text for path, text in pages().items() if " copy/" not in path}
        if size == 1:
            texts = {path: text[:350] + "\n" for path, text in texts.items()}
        elif size == 64:
            texts = {path.replace("/Log ", f"/Shelf {n % 3}/Log "): text + f"\n[[Log {(n + 1) % len(texts)}]]\n"
                     for n, (path, text) in enumerate(texts.items())}
        await prepare(client, vault_root, texts)
        state = read_engine_search_state.search_frame_state(vault_root)["vectors"]
        assert state and state.get("block_rows") == size and "encoder" not in state, state
        ranked = 0
        for n in range(110):
            args = {"query": " ".join(rng.sample(WORDS, rng.randrange(2, 6))), "limit": rng.choice([1, 3, 10])}
            if n % 3 == 0:
                args["types"] = ["insight"]
            row = await compared(client, reader, vault_root, log, args)
            ranked += any("vector_rank" in hit["signals"] for hit in row["top_k"])
        assert ranked
        from evermatter import read_engine_client

        resident = read_engine_client.probe(engine[1])["resident"]
        for part in ("encoder", "page_vectors"):
            assert resident[part]["state"] == "absent", resident
        # The door cannot establish an unrestricted read after a folder closes.
        rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
        folder = INSIGHTS.removeprefix("Knowledge Base/")
        rules.write_text(f"excluded: [{folder!r}]\n", encoding="utf-8")
        try:
            args = {"query": "kelp"}
            refused = await asyncio.to_thread(engine_search, reader, vault_root, args)
            assert not refused.served, refused.reason
            reply = await python_search(client, args)
            assert "Log " not in json.dumps(reply["hits"])
        finally:
            rules.unlink()
        print(f"CELL block={size} equal=110 ranked={ranked} restricted=1")

    with cell(vault_root, engine, monkeypatch, size):
        owners_searches(scenario)


def test_one_query_and_safe_failures(vault_root, engine, owners_searches, monkeypatch):  # noqa: F811
    async def scenario(client, reader, log):
        root, args = vault_root, {"query": "kelp lantern"}
        await prepare(client, root, pages())

        async def ask():
            return await asyncio.to_thread(engine_search, reader, root, args)

        def current():
            return read_engine_search_state.search_frame_state(root)["vectors"]

        for rows in ("", "0", "-1", "many", str(embedding_index.EmbeddingIndex.DISK_BLOCK_ROWS + 1)):
            with monkeypatch.context() as patch:
                patch.setenv(read_engine_query.BLOCK_ROWS_ENV, rows)
                assert current() is None and not (await ask()).served
        frame = current()
        assert frame and not frame["unchecked"], frame
        from evermatter import cloud_cell

        with monkeypatch.context() as desktop:
            desktop.setattr(cloud_cell, "resource_policy", lambda env=None: "legacy")
            enabled = current()
            desktop.delenv(read_engine_query.BLOCK_ROWS_ENV)
            assert enabled and "encoder" in enabled and current() == enabled
        sidecar = frame["sidecar"]
        for recall in (False, True):
            query = args["query"] * 80
            wanted = (embeddings.embed_activation_query_if_loaded(query) if recall else
                      embeddings.encode_query(embeddings.get_embedding_index(root), query))
            request = {"text": query, "recall": recall, "file": sidecar["file"],
                       "fingerprint": sidecar["fingerprint"][1]}
            got = link.query_vector(request, time.monotonic() + 1)
            assert got is not None and np.array_equal(np.asarray(got, dtype=np.float32), wanted)

        assert link.query_vector({**request, "fingerprint": "another space"}, time.monotonic() + 1) is None
        assert read_engine_query.encode(root, {**request, "until": time.monotonic() - 1}) is None
        with monkeypatch.context() as patch:
            patch.setattr(embeddings, "_MODEL", None)
            assert not (await ask()).served
        await compared(client, reader, root, log, args)
        with embeddings._MODEL_LOCK:
            assert not (await ask()).served
        with monkeypatch.context() as patch:
            patch.setattr(read_engine_query, "WAIT_SECONDS", 0.01)
            patch.setattr(read_engine_query, "encode", lambda *_: time.sleep(0.1))
            assert not (await ask()).served
        with monkeypatch.context() as patch:
            patch.setattr(recall_migration, "building_sidecar", lambda _: root / "building")
            assert not (await ask()).served
        with monkeypatch.context() as patch:
            patch.setattr(recall_migration, "coverage_unchecked", lambda _: True)
            assert not (await ask()).served

        with closing(sqlite3.connect(index_paths.sidecar_path(root))) as conn:
            row, blob = conn.execute("SELECT rowid, vector FROM chunks ORDER BY rowid DESC LIMIT 1").fetchone()
            for bad in (blob[:-1], bytes(len(blob)), np.full(len(blob) // 4, np.nan, np.float32).tobytes()):
                with conn:
                    conn.execute("UPDATE chunks SET vector=? WHERE rowid=?", (bad, row))
                try:
                    assert not (await ask()).served
                finally:
                    with conn:
                        conn.execute("UPDATE chunks SET vector=? WHERE rowid=?", (blob, row))
        await compared(client, reader, root, log, args)

    with cell(vault_root, engine, monkeypatch, 3) as link:
        owners_searches(scenario)


def test_a_save_before_release_restarts_in_python(vault_root, engine, owners_searches, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from test_read_page_parity import SURFACE, owner_frame

    from evermatter import capabilities, read_door_search, read_door_serve, read_engine_client
    from evermatter.read_door_process import DOOR

    async def scenario(client, reader, log):
        root, args = vault_root, {"query": "kelp lantern"}
        texts = pages()
        await prepare(client, root, texts)
        monkeypatch.setattr(read_engine_client, "client", lambda: reader)

        def ask():
            frame = owner_frame(root)
            attempt = SimpleNamespace(remaining_ms=lambda: 5000, command=None, timings={}, rehearsal=False)
            held = SimpleNamespace(window=SimpleNamespace(**frame["store"]), boundary=frame["digests"]["connector_boundary"],
                                   governance=read_engine_client.governance_digest(root))
            command = SimpleNamespace(name=read_door_search.COMMAND)
            with capabilities.active_surface(SURFACE):
                return read_door_serve._ask(attempt, held, command, root, args, time.monotonic())

        # A cell can serve from the worker process without a separate Python door.
        monkeypatch.setattr(DOOR, "link", None)
        with read_engine_query._LOCAL_SLOT:
            with pytest.raises(read_door_serve.Pass) as stopped:
                await asyncio.to_thread(ask)
            assert stopped.value.reason == "vector_lane"
        answer = await asyncio.to_thread(ask)
        assert answer.served and answer.reply == await python_search(client, args)
        request = reader.request

        def write_before_release(*positional, **named):
            result = request(*positional, **named)
            assert result.served
            path = next(iter(texts))
            save(root, path, texts[path] + "\nAnother tide.\n")
            return result

        monkeypatch.setattr(reader, "request", write_before_release)
        with pytest.raises(read_door_serve.Pass) as stopped:
            await asyncio.to_thread(ask)
        assert stopped.value.reason == "store_moved"

    with cell(vault_root, engine, monkeypatch, 3):
        owners_searches(scenario)

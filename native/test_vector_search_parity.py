"""Compare the engine's vector lane with Python's, over an encoder small enough to build here.

The model reads its tokenizer file and its graph as the served one does, so the engine's own encoder, its rows of
the vector sidecar and its order of the hits all meet Python's. Only the vectors' scores may differ, by a rounding:
Python and the engine sum the same products in another order.

``PYTHONPATH=tests pytest -p conftest native/test_vector_search_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import random
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_read_page_parity import (  # noqa: E402
    INSIGHTS,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    save,
    vault_root,  # noqa: F401
)
from test_search_paging_parity import same_list  # noqa: E402
from test_search_parity import (  # noqa: E402
    KEPT,
    PAGES,
    engine_search,
    extracted,
    file_page,
    link_names,
    logged_searches,
    media_note,
    public_call,
    python_search,
    same_search,
    seed_people,
    serving,
    settled,
)

from evermatter import (  # noqa: E402
    clip_index,
    clip_query,
    embedding_backend,
    embeddings,
    find,
    index_paths,
    kbdir,
    media_models,
    ranking_config,
    read_door_search,
    read_engine_client,
    read_engine_search_state,
    readiness,
    recall_migration,
    recall_space,
)
from evermatter.embedding_index import StoreStamp  # noqa: E402
from evermatter.vault_store import read, vector_coverage, vectors  # noqa: E402

pytestmark = pytest.mark.timeout(400)

MODEL, WIDTH = "some-org/tiny-encoder", 32
WORDS = "kelp harbor tide stone wall survey census anchor winter rope lantern pilot".split()
#: Words of the pages, words that no page holds, words the encoder does not know, and a text with odd whitespace.
SEARCHES = (
    "kelp", "harbor tide", "lantern pilot winter rope", "absent matter", "zzz", "  stone \u00a0 wall\t ",
    "latest anchor", "links to the survey", '"rope lantern"', "what is a the of",
)


def tokenizer_json() -> dict:
    """A vocabulary of the words above in the shape of the served model's file."""
    special = ["<s>", "<pad>", "</s>", "<unk>"]
    part = {name: {"SpecialToken": {"id": name, "type_id": 0}} for name in special}
    single = [part["<s>"], {"Sequence": {"id": "A", "type_id": 0}}, part["</s>"]]
    # A number of its own in each title keeps the pages' first rows apart. When rows that score alike could change
    # places in the reply, the engine refuses.
    words = [*WORDS, *map(str, range(100))]
    pieces = [(f"\u2581{word}", -2.0) for word in words] + [(piece, -6.0) for piece in "\u2581abcdefghijklmnopqrstuvwxyz"]
    # A character map without a rule: its 256 units let no byte begin one.
    charsmap = (1024).to_bytes(4, "little") + bytes(1024)
    return {
        "version": "1.0", "truncation": None, "padding": None, "decoder": None,
        "added_tokens": [
            {"id": at, "content": name, "single_word": False, "lstrip": False, "rstrip": False, "normalized": False,
             "special": True} for at, name in enumerate(special)
        ],
        "normalizer": {"type": "Sequence", "normalizers": [
            {"type": "Precompiled", "precompiled_charsmap": base64.b64encode(charsmap).decode()},
            {"type": "Replace", "pattern": {"Regex": " {2,}"}, "content": " "},
        ]},
        "pre_tokenizer": {"type": "Metaspace", "replacement": "\u2581", "prepend_scheme": "always", "split": True},
        "post_processor": {
            "type": "TemplateProcessing", "single": single, "pair": [*single, {"Sequence": {"id": "B", "type_id": 1}}],
            "special_tokens": {
                name: {"id": name, "ids": [special.index(name)], "tokens": [name]} for name in ("<s>", "</s>")
            },
        },
        "model": {"type": "Unigram", "unk_id": 3, "byte_fallback": False,
                  "vocab": [*((name, 0.0) for name in special), *pieces]},
    }


def install_encoder(folder: Path, monkeypatch) -> None:
    """Serve a tiny model from ``folder`` as the recall model: its first state mixes the mean of the text's tokens."""
    onnx = pytest.importorskip("onnx")
    from onnx import TensorProto, helper, numpy_helper

    spec = tokenizer_json()
    rng = np.random.default_rng(7)
    table = rng.standard_normal((len(spec["model"]["vocab"]), WIDTH)).astype(np.float32)
    table[:3] *= 0.1
    graph = helper.make_graph(
        [
            helper.make_node("Gather", ["table", "input_ids"], ["embedded"]),
            helper.make_node("ReduceMean", ["embedded"], ["mean"], axes=[1], keepdims=1),
            helper.make_node("Add", ["embedded", "mean"], ["mixed"]),
            helper.make_node("Tanh", ["mixed"], ["activated"]),
            helper.make_node("MatMul", ["activated", "weight"], ["token_embeddings"]),
        ],
        "tiny",
        [helper.make_tensor_value_info("input_ids", TensorProto.INT64, ["batch", "sequence"])],
        [helper.make_tensor_value_info("token_embeddings", TensorProto.FLOAT, ["batch", "sequence", WIDTH])],
        [
            numpy_helper.from_array(table, "table"),
            numpy_helper.from_array(rng.standard_normal((WIDTH, WIDTH)).astype(np.float32), "weight"),
        ],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 8
    served = embedding_backend.ServedArtifact(
        revision="0" * 40, source=(), quantization=embedding_backend.ORT_DYNAMIC_INT8,
        file_format=embedding_backend.ONNX_EXTERNAL_DATA, allow_local_build=True,
    )
    monkeypatch.setenv(embedding_backend.ARTIFACT_DIR_ENV, str(folder / "artifacts"))
    monkeypatch.setitem(embedding_backend._SERVED, MODEL, served)
    monkeypatch.setitem(embedding_backend._DECLARED, MODEL, ("harbor: ", "", "cls", "<pad>"))
    monkeypatch.setattr(embedding_backend, "_COLLAPSES_WHITESPACE", frozenset({MODEL}))
    monkeypatch.setitem(recall_space.DECLARED_DIMS, MODEL, WIDTH)

    artifact = embedding_backend.artifact_dir(MODEL, served)
    artifact.mkdir(parents=True)
    graph_file, weights = served.files
    onnx.save_model(model, str(artifact / graph_file), save_as_external_data=True, all_tensors_to_one_file=True,
                    location=weights, size_threshold=0)
    manifest = {**embedding_backend._artifact_identity(MODEL, served),
                "digest": embedding_backend._artifact_digest(artifact, served.files)}
    (artifact / embedding_backend._ARTIFACT_MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "tokenizer.json").write_text(json.dumps(spec), encoding="utf-8")

    def resolve(_model: str, filename: str, _revision: str | None = None) -> str:
        path = folder / filename
        if not path.is_file():
            raise FileNotFoundError(filename)
        return str(path)

    monkeypatch.setattr(embedding_backend, "_resolve", resolve)
    # The desktop install prefers torch for other models; a served model runs its ONNX artefact there as well.
    monkeypatch.setenv(embedding_backend.BACKEND_ENV, embedding_backend.TORCH)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "MODEL_NAME", MODEL)
    monkeypatch.setattr(embeddings, "_MODEL", None)
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)


def install_picture_encoder(monkeypatch) -> None:
    """Serve a tiny query encoder for pictures beside `install_encoder`'s: the mean of the token vectors, widened."""
    onnx = pytest.importorskip("onnx")
    from onnx import TensorProto, helper, numpy_helper

    special = ["[PAD]", "[UNK]", "[CLS]", "[SEP]"]
    part = {name: {"SpecialToken": {"id": name, "type_id": 0}} for name in special}
    single = [part["[CLS]"], {"Sequence": {"id": "A", "type_id": 0}}, part["[SEP]"]]
    pieces = [*special, *WORDS, *"abcdefghijklmnopqrstuvwxyz", *(f"##{letter}" for letter in "abcdefghijklmnopqrstuvwxyz")]
    tokenizer = {
        "version": "1.0", "truncation": None, "padding": None,
        "added_tokens": [
            {"id": at, "content": name, "single_word": False, "lstrip": False, "rstrip": False, "normalized": False,
             "special": True} for at, name in enumerate(special)
        ],
        "normalizer": {"type": "BertNormalizer", "clean_text": True, "handle_chinese_chars": True,
                       "strip_accents": None, "lowercase": False},
        "pre_tokenizer": {"type": "BertPreTokenizer"},
        "post_processor": {
            "type": "TemplateProcessing", "single": single, "pair": [*single, {"Sequence": {"id": "B", "type_id": 1}}],
            "special_tokens": {
                name: {"id": name, "ids": [special.index(name)], "tokens": [name]} for name in ("[CLS]", "[SEP]")
            },
        },
        "decoder": {"type": "WordPiece", "prefix": "##", "cleanup": True},
        "model": {"type": "WordPiece", "unk_token": "[UNK]", "continuing_subword_prefix": "##",
                  "max_input_chars_per_word": 100, "vocab": {piece: at for at, piece in enumerate(pieces)}},
    }
    rng = np.random.default_rng(13)
    shape = ["batch", "sequence"]
    graph = helper.make_graph(
        [
            helper.make_node("Gather", ["table", "input_ids"], ["embedded"]),
            helper.make_node("ReduceMean", ["embedded"], ["mean"], axes=[1], keepdims=0),
            helper.make_node("ReduceMax", ["attention_mask"], ["mask"], axes=[1], keepdims=1),
            helper.make_node("Cast", ["mask"], ["kept"], to=TensorProto.FLOAT),
            helper.make_node("Mul", ["mean", "kept"], ["pooled"]),
            helper.make_node("MatMul", ["pooled", "weight"], ["sentence_embedding"]),
        ],
        "tiny-pictures",
        [helper.make_tensor_value_info(name, TensorProto.INT64, shape) for name in ("input_ids", "attention_mask")],
        [helper.make_tensor_value_info("sentence_embedding", TensorProto.FLOAT, ["batch", clip_index.CLIP_DIM])],
        [
            numpy_helper.from_array(rng.standard_normal((len(pieces), WIDTH)).astype(np.float32), "table"),
            numpy_helper.from_array(rng.standard_normal((WIDTH, clip_index.CLIP_DIM)).astype(np.float32), "weight"),
        ],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 8
    spec = media_models.model_spec("image-query")
    spec["artifact"] = {**spec["artifact"], "digest": None}
    served = media_models.artifact_spec(spec)
    artifact = embedding_backend.artifact_dir(spec["model"], served)
    artifact.mkdir(parents=True)
    graph_file, weights = served.files[:2]
    onnx.save_model(model, str(artifact / graph_file), save_as_external_data=True, all_tensors_to_one_file=True,
                    location=weights, size_threshold=0)
    for name in served.files[2:]:
        held = {spec["tokenizer_file"]: tokenizer, spec["tokenizer_config_file"]: {"pad_token": "[PAD]"}}
        (artifact / name).write_text(json.dumps(held.get(name, {})), encoding="utf-8")
    digest = embedding_backend.artifact_sha256(artifact, served.files)
    spec["artifact"]["digest"] = digest
    original = media_models.model_spec
    monkeypatch.setattr(media_models, "model_spec", lambda kind: spec if kind == "image-query" else original(kind))
    identity = embedding_backend._artifact_identity(spec["model"], media_models.artifact_spec(spec))
    (artifact / embedding_backend._ARTIFACT_MANIFEST).write_text(
        json.dumps({**identity, "digest": digest[:16]}), encoding="utf-8")
    monkeypatch.setattr(embeddings, "_CLIP_QUERY_MODEL", None)
    monkeypatch.delenv("EVERMATTER_DISABLE_CLIP", raising=False)


def pages() -> dict[str, str]:
    """Pages of one to six passages over the encoder's own words."""
    rng = random.Random(11)
    texts = {}
    for at in range(24):
        passages = [" ".join(rng.choices(WORDS, k=90)) + "." for _ in range(rng.choice([1, 1, 2, 6]))]
        # A passage of a page starts with its title, and a day without quotes is none.
        title = {3: "2025-01-04 rope log 3", 4: "2025-01-05"}.get(at, f"Log {at}")
        texts[f"{INSIGHTS}/Log {at}.md"] = (
            f"---\ntype: insight\ntitle: {title}\nupdated: 2025-01-{at + 1:02}\n---\n\n# Log {at}\n\n"
            + "\n\n".join(passages) + "\n"
        )
    # An old copy has the vector of the text that replaced it. The worker ranks the two in either order, and their
    # status decides which one leads.
    for status in ("active", "superseded"):
        texts[f"{INSIGHTS}/{status} copy/Log 90.md"] = (
            f"---\ntype: insight\ntitle: Log 90\nstatus: {status}\nupdated: 2025-02-01\n---\n\n# Log 90\n\n"
            + "lantern pilot " * 40 + "\n"
        )
    return texts


def scores(name: str, ours: list[dict], theirs: list[dict]) -> list[list[float | None]]:
    """Take the scores out of the hits of each side, and each rank that no rule decides: pages that score alike stand in the
    worker's or the engine's own order, which moves one of them by fewer places than there are of them. A copy has such a
    neighbour also when the search does not show it."""
    found = [[hit["signals"].pop(name, None) for hit in hits] for hits in (ours, theirs)]
    rank = name.replace("score", "rank")
    for at, pair in enumerate(zip(ours, theirs, strict=False)):
        alike = max(sum(None not in (side[at], other) and abs(side[at] - other) <= 1e-6 for other in side) for side in found)
        alike = max(alike, 2 * (" copy/" in (pair[0]["path"] or "")))
        places = [hit["signals"].get(rank) for hit in pair]
        if alike > 1 and None not in places and abs(places[0] - places[1]) < alike:
            for hit in pair:
                del hit["signals"][rank]
    return found


def seeded(patch, most: int) -> None:
    """Let the graph start from this many pages of each lane."""
    patch.setattr(ranking_config, "_ACTIVE_RANKING", dataclasses.replace(ranking_config.DEFAULT_RANKING, graph_seed_cap=most))
    patch.setattr(ranking_config, "_ACTIVE_RANKING_LOADED", True)


async def embedded(root: Path) -> None:
    """Wait for the vectors of every page, and again for the names of the links. The server embeds on a thread of its own
    as well."""
    for _ in range(1200):
        drained = await asyncio.to_thread(vectors.drain, root)
        assert drained.blocked is None, drained
        if not (drained.more or drained.owed) and await link_names(root):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("the pages were not embedded")


async def warmed(client, engine_client, root: Path) -> None:
    """Both load what they keep in memory with the first search after a change of the pictures' vectors or after a
    start. A vault as small as this one loads while that search waits, unless the machine is busy. The engine keeps the
    statements' vectors apart from those of the pages, and loads them with the first search that ranks statements."""
    await python_search(client, {"query": "kelp"})
    waiting = [{"query": "kelp"}, {"query": "kelp", "options": {"result_level": "unit"}}]
    for _ in range(1200):
        first = await asyncio.to_thread(engine_search, engine_client, root, waiting[0])
        if first.reason != "warming":
            del waiting[0]
            if not waiting:
                return
            continue
        await asyncio.sleep(0.2)
    raise AssertionError(f"the engine did not load what it keeps: {first}")


async def compared(client, engine_client, root: Path, log: Path, args: dict) -> dict:
    """The search's logged row, after the engine's reply and row were found equal but for a rounding of the scores."""
    served = await asyncio.to_thread(engine_search, engine_client, root, args)
    before = len(logged_searches(log))
    oracle = await python_search(client, args)
    [row] = logged_searches(log)[before:]
    assert (served.status, served.reason) == ("served", None), (args, oracle)
    for name in ("vector_score", "clip_score"):
        ours, theirs = scores(name, served.intents[0]["top_k"], row["top_k"])
        assert [score is None for score in ours] == [score is None for score in theirs], (args, name)
        assert all(a is None or abs(a - b) <= 2e-4 for a, b in zip(ours, theirs, strict=True)), (args, name)
    options = args.get("options", {})
    if {"categories", "kinds", "result_level"} & options.keys():
        assert read_door_search.known_refusal({**args, **options}) is None, args
        same_list(oracle, served, row, root, str(args))
    else:
        same_search(oracle, served, row, str(args))
    return row


@pytest.fixture
def owners_searches(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """Run a scenario with a client of the server and one of the engine, over the tiny encoder and an own query log."""
    install_encoder(tmp_path / "model", monkeypatch)
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)

    def run(scenario) -> None:
        async def served() -> None:
            async with serving() as client:
                # The first write through the service makes the index of pending writes, which the engine asks.
                await client.call_tool(*public_call(*PAGES[0]))
                await scenario(client, engine_client, tmp_path / "log" / "queries.jsonl")

        readiness.reset()
        try:
            asyncio.run(served())
        finally:
            readiness.reset()

    return run


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_engine_ranks_by_vectors_as_python_does(vault_root, owners_searches, monkeypatch):  # noqa: F811
    async def scenario(client, engine_client, log):
        texts = pages()
        for path, text in texts.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(texts))
        await embedded(vault_root)
        await warmed(client, engine_client, vault_root)
        signals = set()
        for query in SEARCHES:
            row = await compared(client, engine_client, vault_root, log, {"query": query})
            signals |= {name for hit in row["top_k"] for name in hit["signals"]}
        assert {"vector_rank", "bm25_rank"} <= signals
        # Under a filter the engine reads the first rows alone, and the rest when the reply depends on them. A hit that it
        # takes from a rounded score then states another score or place than the engine that reads every row.
        with monkeypatch.context() as patch:
            seeded(patch, 2)
            for query in SEARCHES:
                await compared(client, engine_client, vault_root, log, {"query": query, "types": ["insight"]})
                for limit in (1, 3, 10):
                    args, replies = {"query": query, "types": ["insight"], "detail": "full", "limit": limit}, []
                    for rows in (1000, 3, 8, 20):
                        patch.setattr(read_engine_search_state, "FIRST_ROWS", rows)
                        reply = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                        replies.append((reply.status, reply.reason, reply.reply, reply.records, reply.intents))
                    assert all(reply == replies[0] for reply in replies), args
        # A detailed hit states its place and its score, so the engine refuses it when two pages can change places.
        served, copies = 0, {path for path in texts if " copy/" in path}
        for query in SEARCHES:
            args = {"query": query, "detail": "full"}
            reply = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
            if reply.reason != "vector_lane":
                await compared(client, engine_client, vault_root, log, args)
                served += 1
        assert served > len(SEARCHES) // 2
        # A vault can hold one text twice. The worker ranks the copies in either order, so a hit of one cannot state its
        # place. Where the status of each alone decides which one leads, the reply is the worker's.
        args = {"query": "lantern pilot", "detail": "full", "limit": len(texts)}
        reply = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
        assert reply.reason == "vector_lane", reply
        row = await compared(client, engine_client, vault_root, log, {"query": "lantern pilot", "limit": len(texts)})
        alike = {hit["path"] for hit in row["top_k"] if "vector_rank" not in hit["signals"]}
        assert copies <= alike, "the search shows both copies"
        # The graph starts from one of the two copies, and it is not known which one the worker takes. Neither leads to a
        # page that the lanes lack, so the reply is the same. A short list shows one copy alone.
        with monkeypatch.context() as patch:
            seeded(patch, 1)
            await compared(client, engine_client, vault_root, log, {"query": "lantern pilot", "limit": 4})

        # The engine follows an edited page: its old rows must not answer, and its new ones must.
        edited = next(iter(texts))
        await asyncio.to_thread(save, vault_root, edited, texts[edited] + "\nlantern lantern lantern pilot.\n")
        await settled(vault_root, [edited])
        await compared(client, engine_client, vault_root, log, {"query": "lantern pilot"})
        await embedded(vault_root)
        await compared(client, engine_client, vault_root, log, {"query": "lantern pilot"})

    owners_searches(scenario)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_pages_that_wait_for_their_vector_stand_where_python_puts_them(vault_root, owners_searches, monkeypatch):  # noqa: F811
    """A page without a vector yet takes its word rank in the lane by meaning, and the reply counts such pages."""

    async def scenario(client, engine_client, log):
        texts = pages()
        for path, text in texts.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(texts))
        await embedded(vault_root)
        await warmed(client, engine_client, vault_root)
        before = {query: (await python_search(client, {"query": query}))["hits"] for query in SEARCHES}
        # The server's own thread would embed the pages while the searches are compared.
        monkeypatch.setattr(vectors, "drain", lambda *args, **options: vectors.Drained(blocked="held by the test"))
        waiting = [f"{INSIGHTS}/Log {at}.md" for at in (2, 9, 17)]
        await asyncio.to_thread(vectors.owe, vault_root, waiting)
        # A save would also have changed the store, which the server's kept results depend on.
        find.clear_cache()
        moved = 0
        for query in SEARCHES:
            for args in ({"query": query}, {"query": query, "types": ["insight"], "limit": 3}):
                await compared(client, engine_client, vault_root, log, args)
            reply = await python_search(client, {"query": query})
            assert "3 saved pages are still being indexed" in reply["notice"]
            moved += [hit["title"] for hit in reply["hits"]] != [hit["title"] for hit in before[query]]
        assert moved, "no search ranks a page that waits"
        # The filter leaves none of them, so the reply counts none.
        row = await compared(client, engine_client, vault_root, log, {"query": SEARCHES[0], "types": ["entity"]})
        assert not {hit["path"] for hit in row["top_k"]} & set(waiting)

    owners_searches(scenario)


def imported() -> dict[str, str]:
    """Pages longer than an opening. The first opens on another subject than the word that it then repeats, the second and
    the third are scenes of one film, and the rest are of every word."""
    rng = random.Random(23)
    film = f"{KEPT}/video/regatta.mp4"
    said = {f"{INSIGHTS}/Log 40.md": "stone wall " * 50 + "\n\n" + "kelp " * 60}
    texts = {path: f"---\ntype: insight\ntitle: Log 40\nupdated: 2025-03-01\n---\n\n# Log 40\n\n{text}\n"
             for path, text in said.items()}
    for at in (1, 2):
        scene = f"{film}.frames/scene-00{at}-t{at}0000ms.jpg"
        texts[f"{scene}.md"] = file_page(
            40 + at, f"Scene {at}", extracted(" ".join(rng.choices(WORDS, k=120))), parent_media=film,
            evidence_file=scene, frame_ts=10.0 * at, media_type="image")
    for at in range(41, 50):
        texts[f"{INSIGHTS}/Log {at}.md"] = (
            f"---\ntype: insight\ntitle: Log {at}\nupdated: 2025-03-{at - 30}\n---\n\n# Log {at}\n\n"
            + " ".join(rng.choices(WORDS, k=rng.choice((90, 200)))) + "\n")
    return texts


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_pages_found_by_their_opening_stand_where_python_puts_them(vault_root, owners_searches, monkeypatch):  # noqa: F811
    """Catches an engine that leaves the opening of a page out, that serves one cut from an earlier text, that ranks the
    page by its opening alone, or that cannot read a sidecar from before the first opening."""

    async def scenario(client, engine_client, log):
        texts, film = pages(), f"{KEPT}/video/regatta.mp4"
        texts[f"{film}.md"] = file_page(39, "Regatta", extracted("Boats gather."), media_type="video", evidence_file=film)
        for path, text in texts.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(texts))
        await embedded(vault_root)
        await warmed(client, engine_client, vault_root)
        # Only this test drains now: turns of eight openings, and no full pass while others wait for theirs.
        drain = vectors.drain
        monkeypatch.setattr(vectors, "drain", lambda *args, **options: vectors.Drained(blocked="held by the test"))
        for name, value in {"PAGES_PER_TURN": 4, "OPENINGS_PER_TURN": 8, "FULL_PASSES_SHARE": 0}.items():
            monkeypatch.setattr(vectors, name, value)
        fresh = imported()
        for path, text in fresh.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(fresh))

        async def by_meaning(waiting: int) -> set[str]:
            """The new pages that both sides rank by meaning in the same searches, where so many pages wait."""
            find.clear_cache()
            found = set()
            for query in SEARCHES:
                for args in ({"query": query, "limit": 30}, {"query": query, "types": ["insight"], "limit": 3}):
                    row = await compared(client, engine_client, vault_root, log, args)
                    found |= {hit["path"] for hit in row["top_k"] if "vector_rank" in hit["signals"]}
                reply = await python_search(client, {"query": query})
                assert f"{waiting} saved pages are still being indexed" in reply["notice"]
            return found & fresh.keys()

        index = embeddings.get_embedding_index(vault_root)

        def opened() -> set[str]:
            with index.store_record() as record:
                return set(record.openings())

        assert not opened() and not await by_meaning(len(fresh))

        drained = await asyncio.to_thread(drain, vault_root)
        scenes = {path for path in fresh if ".frames/" in path}
        assert drained.opened == len(opened()) == 8 and scenes < opened(), drained
        assert await by_meaning(len(fresh)) == opened() - scenes, "a scene is served as its film"

        # The opening of an edited page names words that the page no longer has.
        edited, failed = f"{INSIGHTS}/Log 41.md", f"{INSIGHTS}/Log 42.md"
        await asyncio.to_thread(save, vault_root, edited, fresh[edited].replace("kelp", "rope"))
        await settled(vault_root, [edited])
        # A page whose full pass failed for good waits no longer, and its opening still finds it.
        with read.snapshot(vault_root) as view:
            meta = view.page_meta(failed)
        for _ in range(vector_coverage.FAILED_ATTEMPTS):
            index.record_store_stamps({failed: StoreStamp(vectors._basis(meta), meta.revision, owed=True)})
        assert {edited, failed} < opened()
        assert await by_meaning(len(fresh) - 1) == opened() - scenes - {edited}

    owners_searches(scenario)


def statements() -> dict[str, str]:
    """Pages of statements over the encoder's own words. Each has a number of its own, so no two score alike."""
    rng = random.Random(31)
    numbers = iter(range(100))

    def said() -> str:
        return " ".join([*rng.choices(WORDS, k=rng.choice((2, 6, 18))), str(next(numbers))])

    texts = {}
    for at in range(24):
        lines = [f"- [{rng.choice(('finding', 'risk'))}] {said()}" for _ in range(3)]
        if at == 5:
            lines[0] += " beside [[Tally 6]]"
        # A page without an id goes by its path.
        name = f"exomem_id: 00000000-0000-4000-8000-{at:012d}\n" if at % 2 else ""
        texts[f"{INSIGHTS}/Tally {at}.md"] = (
            f"---\n{name}type: {'pattern' if at % 4 else 'insight'}\nstatus: {'superseded' if at % 6 == 1 else 'active'}\n"
            f"updated: 2025-02-{at + 1:02}\n---\n\n# Tally {at}\n\n## Observations\n\n" + "\n".join(lines)
            + f"\n\n## Decision\n\n{said()}\n")
    return texts


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_statements_of_a_category_rank_by_vectors_as_python_does(vault_root, owners_searches, monkeypatch):  # noqa: F811
    """Catches statements that only their words place, a lane with the weight of the other one, and a statement without a
    vector that sinks below the others or that the reply does not mention. Among all statements it catches one that the
    vectors propose and that keeps the score of the word index, which Python then gives to none."""
    rng = random.Random(37)

    async def scenario(client, engine_client, log):
        texts = statements()
        for path, text in texts.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(texts))
        await embedded(vault_root)
        await warmed(client, engine_client, vault_root)

        async def drawn(times: int) -> tuple[list[dict], list[dict]]:
            """The rows of the hits that both sides gave to these searches, and the searches that went back."""
            rows, back = [], []
            for _ in range(times):
                options = rng.choice(({"categories": ["finding"]}, {"categories": ["finding", "risk"]}, {"kinds": ["decision"]},
                                      {"kinds": ["observation"], "categories": ["risk"]}, *[{"result_level": "unit"}] * 3))
                query = " ".join(rng.choices([*WORDS, "absent", "zzz", "Stra\u00dfe"], k=rng.choice((1, 2, 4))))
                args = {"query": query, "limit": rng.choice((1, 3, 10, 40)), "options": options}
                args |= rng.choice(({}, {}, {"types": ["insight"]}, {"filters": {"page.status": {"$ne": "superseded"}}}))
                more = {}
                for _ in range(2):
                    reply = await asyncio.to_thread(engine_search, engine_client, vault_root, args | more)
                    if reply.reason == "vector_lane":
                        back.append(args | more)
                        break
                    if reply.reason == "unit_search_unported":
                        # Python then says that a statement can be missing.
                        assert "result_level" in options and "notice" in await python_search(client, args | more), args | more
                        back.append(args | more)
                        break
                    rows += (await compared(client, engine_client, vault_root, log, args | more))["top_k"]
                    if "continuation" not in reply.reply:
                        break
                    more = {"more": reply.reply["continuation"]}
            return rows, back

        rows, back = await drawn(90)
        assert len(back) < 20, back
        lanes = [{name for name in ("bm25_rank", "vector_rank") if name in row["signals"]} for row in rows]
        assert {"vector_rank"} in lanes and {"bm25_rank", "vector_rank"} in lanes, "control: both lanes rank"
        among_all = {"query": "kelp harbor", "limit": 100, "options": {"result_level": "unit"}}
        rows = (await compared(client, engine_client, vault_root, log, among_all))["top_k"]
        lanes = [{"bm25_rank", "vector_rank"} & row["signals"].keys() for row in rows]
        assert {"vector_rank"} in lanes and {"bm25_rank", "vector_rank"} in lanes, "control: both lanes propose"

        # One page waits for its vectors, and one has the vectors of its last text.
        monkeypatch.setattr(vectors, "drain", lambda *_args, **_options: vectors.Drained(blocked="held by this test"))
        fresh, edited = f"{INSIGHTS}/Fresh tally.md", next(iter(texts))
        waiting = {
            fresh: "# Fresh tally\n\n- [finding] kelp harbor kelp 97\n- [risk] rope pilot 98\n- [omen] kelp stone 99\n",
            edited: texts[edited].replace("- [", "- [finding] kelp tide wall\n- [", 1),
        }
        for path, text in waiting.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(waiting))
        await drawn(40)
        kelp = {"query": "kelp", "options": {"categories": ["finding"]}}
        rows = (await compared(client, engine_client, vault_root, log, kelp))["top_k"]
        assert any("vector_rank" not in row["signals"] for row in rows), "control: a statement without a vector is shown"
        said = await python_search(client, kelp)
        assert "matched by their words" in said["notice"] and "continuation" not in said, said
        # No statement of this category has a vector.
        omen = {"query": "kelp", "options": {"categories": ["omen"]}}
        await compared(client, engine_client, vault_root, log, omen)
        assert "One search method failed" in (await python_search(client, omen))["notice"]

        # Every vector and the record of its page name another text, while the stamp of the page still vouches for them.
        with closing(sqlite3.connect(index_paths.sidecar_path(vault_root), timeout=30)) as sidecar, sidecar:
            for path, digest in sidecar.execute("SELECT DISTINCT parent_path, parent_source_hash FROM semantic_unit_vectors").fetchall():
                sidecar.execute("UPDATE meta SET value = replace(value, ?, ?) WHERE key = ?", (digest, "f" * 64, f"occurrence_coverage:{path}"))
            sidecar.execute("UPDATE semantic_unit_vectors SET parent_source_hash = ?", ("f" * 64,))
            sidecar.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'semantic_unit_generation'")
        await warmed(client, engine_client, vault_root)
        assert (await asyncio.to_thread(engine_search, engine_client, vault_root, kelp)).reason == "vectors_behind"

    owners_searches(scenario)


async def photographed(root: Path) -> None:
    """Two pictures with a face of one named person each, their notes embedded."""
    folder = kbdir.managed_root(root).relative_to(root) / "Sources" / "Photos"
    originals = [(folder / f"Inlet {at}.jpg").as_posix() for at in (1, 2)]
    notes = {original + ".md": media_note(original, at) for at, original in enumerate(originals)}
    for path, text in notes.items():
        await asyncio.to_thread(save, root, path, text)
    seed_people(root, {1: [originals[0]], 2: [originals[1]]})
    await settled(root, list(notes))
    await embedded(root)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_search_by_people_without_words_is_served_where_vectors_and_reranking_are_on(
    vault_root, owners_searches, monkeypatch,  # noqa: F811
):
    """Catches a refusal of a ranker for a search that ranks nothing, and a reply that differs from Python's where
    one of the refusals that such a search passes by would have had something to say."""
    monkeypatch.setattr(find, "auto_rerank_allowed_by_policy", lambda: True)

    async def scenario(client, engine_client, log):
        await photographed(vault_root)
        state = read_engine_search_state.search_frame_state(vault_root)
        assert state["auto_rerank"] and state["embeddings"] and state["vectors"], "vectors and reranking must be on"
        args = {"people": ["Vessika"], "detail": "full"}
        assert (await compared(client, engine_client, vault_root, log, args))["top_k"]
        # Python says beside ranked hits that pages may be missing while nothing shows that the vectors cover them.
        with monkeypatch.context() as patch:
            patch.setattr(recall_migration, "coverage_unchecked", lambda _root: True)
            assert read_engine_search_state.search_frame_state(vault_root)["vectors"]["unchecked"]
            await compared(client, engine_client, vault_root, log, args)
        # And a frame without the vectors that the worker ranks by.
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, args, vectors=None)
        before = len(logged_searches(log))
        oracle = await python_search(client, args)
        [row] = logged_searches(log)[before:]
        assert (served.status, served.reason) == ("served", None), served
        same_search(oracle, served, row, str(args))

    owners_searches(scenario)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_search_by_people_with_words_goes_back_before_it_is_encoded(
    vault_root, engine, owners_searches,  # noqa: F811
):
    """Catches a search that is handed back anyway and first costs the time of its encoding."""
    def encoder() -> str:
        return read_engine_client.probe(engine[1])["resident"]["encoder"]["state"]

    async def scenario(client, engine_client, log):
        await photographed(vault_root)
        assert read_engine_search_state.search_frame_state(vault_root)["vectors"], "vectors must be on"
        args = {"people": ["Vessika"], "query": "quay"}
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
        assert (served.status, served.reason, served.reply) == ("not_served", "people_unported", None)
        assert encoder() == "absent"
        # The control: the same words without people start the encoder.
        await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": "quay"})
        assert encoder() != "absent"

    owners_searches(scenario)


#: Words of other scripts, letters whose case folds to several, and a mark beside a word. No page holds one.
OTHERS = ("Stra\u00dfe", "cafe\u0301", "\ufb01n", "\uff2b\uff25\uff2c\uff30", "\u6f6e\u6c50\u8a18\u9332", "\u05d2\u05d0\u05d5\u05ea", "kelp\u00b2",
          "\u0130sland", "latest\u0301")


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_long_questions_and_other_scripts_rank_by_vectors_as_python_does(vault_root, owners_searches):  # noqa: F811
    """Catches an encoder that cuts a long question elsewhere than the worker's, or reads another script as other tokens."""
    rng = random.Random(23)
    questions = ["kelp " * 300, " ".join(WORDS * 14), *(f"{word} harbor" for word in OTHERS)]
    questions += [" ".join(rng.choices([*WORDS, *OTHERS], k=rng.choice((2, 9, 60, 400)))) for _ in range(30)]

    async def scenario(client, engine_client, log):
        texts = pages()
        for path, text in texts.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(texts))
        await embedded(vault_root)
        await warmed(client, engine_client, vault_root)
        back = []
        for query in questions:
            args = {"query": query, "limit": rng.choice((0, 1, 3, 10))}
            reply = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
            # Two pages that score alike send a search back, as they do for an ordinary question.
            if reply.reason == "vector_lane":
                back.append(args)
                continue
            await compared(client, engine_client, vault_root, log, args)
        assert len(back) < len(questions) // 4, back

    owners_searches(scenario)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_two_copies_of_one_text_stand_as_python_ranks_them_or_the_search_goes_back(vault_root, owners_searches):  # noqa: F811
    """Catches an engine that ranks copies by their paths. The worker does not give one vector one score in each row, so
    which copy leads there depends on where the rows lie, and page one would show the two the other way round."""
    rng = random.Random(5)

    def slip(title: str, words: int = 60) -> str:
        said = " ".join(rng.choices(WORDS, k=words))
        return f"---\ntype: insight\ntitle: {title}\nupdated: 2025-02-01\n---\n\n# {title}\n\n{said}.\n"

    texts, twin = {f"{INSIGHTS}/Slip {at}.md": slip(f"Slip {at}") for at in range(12)}, slip("Twin")
    twins = {f"{INSIGHTS}/copy {name}/Twin.md": twin for name in "ab"}

    async def scenario(client, engine_client, _log):
        for path, text in (texts | twins).items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, [*texts, *twins])
        await embedded(vault_root)
        await warmed(client, engine_client, vault_root)
        served, back, wrong = 0, 0, []
        for query in (*WORDS, "lantern pilot rope", "harbor tide", "stone wall survey census", "winter anchor kelp"):
            for limit in (1, 3, 10, 40):
                args = {"query": query, "limit": limit}
                reply = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                oracle = await python_search(client, args)
                if reply.status == "served":
                    served += 1
                    if reply.reply != oracle:
                        wrong.append(args)
                    continue
                back += 1
                assert reply.reason == "vector_lane", (args, reply.reason)
                # Only the copies are alike, so a search that shows neither of them waits for nobody.
                assert any(hit["title"] == "Twin" for hit in oracle["hits"]), args
        assert not wrong, f"{len(wrong)} of {served} served searches differ: {wrong[:4]}"
        assert served and back, (served, back)

    owners_searches(scenario)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_engine_places_a_cited_recording_after_its_note_as_python_does(vault_root, owners_searches):  # noqa: F811
    """A recording follows the note that lists it when its words are near the query and carry their time."""
    folder = "Evidence/harbor/talks"
    timed = "[00:01] kelp harbor tide.\n[00:02] harbor census kelp.\n[00:03] tide kelp."
    #: The words of each note and what its recording says. The search asks for the words of the first.
    talks = {"near": ("kelp harbor", timed), "far": ("winter anchor", "[00:01] stone wall.\n[00:02] wall stone."),
             "plain": ("lantern pilot", "lantern pilot rope lantern pilot.")}
    note, own = f"{INSIGHTS}/Note near.md", f"Knowledge Base/{folder}/near.wav.md"

    def recording(name: str, spoken: str, kind: str = "audio") -> str:
        return file_page([*talks].index(name) + 1, f"Talk {name}", extracted(spoken), media_type=kind,
                         evidence_file=f"Knowledge Base/{folder}/{name}.wav")

    def noted(name: str, link: str) -> str:
        return (f'---\ntype: insight\ntitle: Note {name}\nsources:\n  - "[[{link}]]"\n'
                f"updated: 2025-03-01\n---\n\n# Note {name}\n\n" + f"{talks[name][0]} " * 40 + "\n")

    async def scenario(client, engine_client, log):
        texts = pages()
        for name, (_written, spoken) in talks.items():
            texts[f"Knowledge Base/{folder}/{name}.wav.md"] = recording(name, spoken)
            texts[f"{INSIGHTS}/Note {name}.md"] = noted(name, f"{folder}/{name}.wav")
        for path, text in texts.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(texts))
        await embedded(vault_root)
        await warmed(client, engine_client, vault_root)

        async def follows(limit: int) -> bool:
            row = await compared(client, engine_client, vault_root, log, {"query": "kelp harbor", "limit": limit})
            shown = [hit["path"] for hit in row["top_k"]]
            return shown[(at := shown.index(note) + 1):at + 1] == [own]

        # The last hit of a short list gives its place to the recording, and a list of one has no place for it.
        assert [limit for limit in (1, 2, 4, 12) if await follows(limit)] == [2, 4, 12]
        # A short name is how a writer links a page whose name is unique. One that names no page finds no recording.
        for link, placed in (("near.wav", True), ("nearer.wav", False), (f"{folder}/near.wav", True)):
            await asyncio.to_thread(save, vault_root, note, noted("near", link))
            await settled(vault_root, [note])
            await embedded(vault_root)
            assert await follows(2) is placed, link
        # The same words in a video count too. Without times they do not, and neither does one word of the search in a talk
        # about something else: chance brings a recording that near to it.
        apart = "[00:01] pilot rope lantern pilot rope kelp lantern pilot.\n[00:02] rope lantern pilot rope lantern rope."
        for spoken, kind, placed in ((timed, "video", True), (re.sub(r"\[.*?\] ", "", timed), "audio", False),
                                     (apart, "audio", False)):
            await asyncio.to_thread(save, vault_root, own, recording("near", spoken, kind))
            await settled(vault_root, [own])
            await embedded(vault_root)
            assert await follows(2) is placed, (kind, spoken)
        # A file outside of the store has the short name as well. Python then finds no recording by it, and only Python knows
        # that file.
        await asyncio.to_thread(save, vault_root, own, recording("near", timed))
        namesake = vault_root / "Workshop/near.wav.md"
        namesake.parent.mkdir()
        namesake.write_text("# Of my own\n", encoding="utf-8")
        await asyncio.to_thread(save, vault_root, note, noted("near", "near.wav"))
        await settled(vault_root, [own, note])
        await embedded(vault_root)
        search = {"query": "kelp harbor", "limit": 2}
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, search)
        shown = [hit["title"] for hit in (await python_search(client, search))["hits"]]
        assert "Note near" in shown and "Talk near" not in shown, ("control", shown)
        assert (served.status, served.reason) == ("not_served", "page_unported")

    owners_searches(scenario)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_engine_ranks_pictures_by_what_they_show_as_python_does(vault_root, owners_searches, monkeypatch):  # noqa: F811
    install_picture_encoder(monkeypatch)
    folder = "Knowledge Base/Evidence/harbor/scans"
    #: Enough pictures for a chance level, of which the first few show a word that a search asks for.
    shown = ["kelp", "kelp", "winter rope", "lantern", "stone wall"]
    names = [f"scan-{at}.png" for at in range(70)]
    clip = f"{folder}/clip.mp4"

    async def scenario(client, engine_client, log):
        texts = pages()
        for at, name in enumerate(names):
            texts[f"{folder}/{name}.md"] = file_page(
                at + 1, f"Scan {at}", "A picture without words.", media_type="image", evidence_file=f"{folder}/{name}")
        texts[f"{clip}.md"] = file_page(90, "Clip", "A film without words.", media_type="video", evidence_file=clip)
        for at, second in enumerate((10, 35), 91):
            image = f"{clip}.frames/scene-0{at}-t{second}000ms.jpg"
            texts[f"{image}.md"] = file_page(at, f"Scene {at}", "A scene.", media_type="image", parent_media=clip,
                                             evidence_file=image, frame_ts=float(second))
        for path, text in texts.items():
            await asyncio.to_thread(save, vault_root, path, text)
        await settled(vault_root, list(texts))
        await embedded(vault_root)

        for image in [path.removesuffix(".md") for path in texts if ".frames/" in path]:
            (vault_root / image).write_bytes(b"")

        encoder, rng = clip_query.OnnxClipQueryEncoder(), np.random.default_rng(3)
        index = clip_index.ClipIndex(vault_root)
        frames = [(12.0, encoder.encode(["rope"])[0]), (40.0, encoder.encode(["survey"])[0])]

        def store(name: str, near: np.ndarray, noise: float) -> None:
            vector = near + noise * rng.standard_normal(clip_index.CLIP_DIM).astype(np.float32) / clip_index.CLIP_DIM**0.5
            index.upsert(f"{folder}/{name}", vector / np.linalg.norm(vector), 1.0)

        for at, name in enumerate(names):
            near = encoder.encode([shown[at]])[0] if at < len(shown) else np.zeros(clip_index.CLIP_DIM, np.float32)
            store(name, near, 0.6)
        await warmed(client, engine_client, vault_root)
        found = set()
        for query in ("kelp", "winter rope", "lantern pilot", "a stone, a wall", "absent topic"):
            row = await compared(client, engine_client, vault_root, log, {"query": query, "limit": 40})
            found |= {hit["path"] for hit in row["top_k"] if "clip_rank" in hit["signals"]}
        # A moment of a video ranks the video, which then names the moment and shows the nearest of its scenes.
        index.upsert_frames(clip, frames, 1.0)
        await warmed(client, engine_client, vault_root)
        await compared(client, engine_client, vault_root, log, {"query": "survey", "limit": 40})
        [hit] = [hit for hit in (await python_search(client, {"query": "survey", "limit": 40}))["hits"] if "clip_match_at" in hit]
        assert (hit["clip_match_at"], hit["scene_match_at"]) == ("0:40", "0:35"), hit

        # A search for pictures alone ranks every picture and by another weight; beside another kind it does neither.
        ranked = {}
        for name, asked in {
            "pictures": {"file_types": ["image"]}, "files": {"file_types": ["image", "document"]},
            "notes": {"types": ["insight"]}, "no pictures": {"options": {"exclude_file_types": ["image"]}},
        }.items():
            row = await compared(client, engine_client, vault_root, log, {"query": "kelp lantern", "limit": 40, **asked})
            ranked[name] = sum("clip_rank" in hit["signals"] for hit in row["top_k"])
        assert ranked["pictures"] > 30 > ranked["files"] > 0 and ranked["notes"] == 0, ranked
        assert ranked["no pictures"] == 1, "the video, by a moment of it"
        assert {f"{folder}/{names[at]}.md" for at in (0, 1, 2)} <= found, "the pictures' vectors rank hits"

        # A picture that shows something else from now on must leave the engine's memory with its old vector.
        store(names[0], encoder.encode(["tide"])[0], 0.1)
        await warmed(client, engine_client, vault_root)
        for query, there in (("kelp", False), ("tide", True)):
            row = await compared(client, engine_client, vault_root, log, {"query": query, "limit": 40})
            [ranked] = [hit["signals"].get("clip_rank") for hit in row["top_k"] if hit["path"] == f"{folder}/{names[0]}.md"] or [None]
            assert (ranked == 1) == there, query

    owners_searches(scenario)

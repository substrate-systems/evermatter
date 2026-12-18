"""The read-engine seam: the per-vault setting, Python's pass-through and the oracle's record and replay.

OpenSpec: serve-search-reads-from-a-rust-core (tasks 1.1 to 1.3). All vectors are fabricated: no model loads.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from test_admitted_ranking_equivalence import QUERIES, _admitted_ranking, _random_vault

from evermatter import embeddings, lexstore, mode, read_engine, readiness
from evermatter import find as find_module

VAULT_SETTING_KEY = "read_engine"
needs_fts = pytest.mark.skipif(not lexstore.fts5_available(), reason="this SQLite build lacks FTS5")


@pytest.fixture(autouse=True)
def _clean_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Each test reads its own config file, with no engine environment and no memoised setting or index."""
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "machine-config.json"))
    for name in (mode.READ_ENGINE_ENV, read_engine.RECORD_ENV, read_engine.REPLAY_ENV):
        monkeypatch.delenv(name, raising=False)
    read_engine.reset_for_tests()
    embeddings.clear_embedding_indexes()
    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()
    yield
    read_engine.reset_for_tests()
    embeddings.clear_embedding_indexes()
    lexstore.reset_memo()
    lexstore.clear_stores()


def _managed(monkeypatch: pytest.MonkeyPatch, managed: bool = True) -> None:
    monkeypatch.setattr(readiness, "runtime_managed", lambda: managed)


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "Knowledge Base").mkdir(parents=True)
    return vault


# --------------------------------------------------------------------------------------------------------------- #
# The setting (task 1.1)
# --------------------------------------------------------------------------------------------------------------- #


def test_a_vault_reads_on_python_unless_a_managed_process_is_told_otherwise(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    assert mode.read_engine_setting(vault) == ("python", None)
    assert read_engine.resolve(vault).engine == "python"
    assert read_engine.engine_for(vault).name == "python"

    mode.write_read_engine(vault, "oracle")
    assert mode.read_engine_setting(vault) == ("oracle", None)
    # A one-shot command never honours it, and status can say why.
    one_shot = read_engine.resolve(vault)
    assert (one_shot.engine, one_shot.configured, one_shot.reason) == ("python", "oracle", "one_shot_process")
    assert read_engine.engine_for(vault).name == "python"
    _managed(monkeypatch)
    assert read_engine.resolve(vault).engine == "oracle"
    assert read_engine.engine_for(vault).name == "oracle"


def test_the_setting_is_per_vault(tmp_path):
    first, second = _vault(tmp_path), tmp_path / "second"
    (second / "Knowledge Base").mkdir(parents=True)
    mode.write_read_engine(first, "oracle")
    assert mode.read_engine_setting(first)[0] == "oracle"
    assert mode.read_engine_setting(second) == ("python", None)


@pytest.mark.parametrize("held", ["fast", 7, ["rust"], None])
def test_an_invalid_value_reads_as_python_with_a_reason(tmp_path, held):
    vault = _vault(tmp_path)
    mode.write_read_engine(vault, "rust")
    config = json.loads(Path(mode.config_path()).read_text())
    key = next(iter(config[VAULT_SETTING_KEY]))
    config[VAULT_SETTING_KEY][key] = held
    Path(mode.config_path()).write_text(json.dumps(config))
    engine, reason = mode.read_engine_setting(vault)
    if held is None:
        # An absent entry is no mistake.
        assert (engine, reason) == ("python", None)
    else:
        assert engine == "python"
        assert reason and "not one of" in reason


def test_a_config_that_is_not_a_map_reads_as_python_with_a_reason(tmp_path):
    vault = _vault(tmp_path)
    Path(mode.config_path()).write_text(json.dumps({VAULT_SETTING_KEY: "rust"}))
    engine, reason = mode.read_engine_setting(vault)
    assert engine == "python" and reason and "not a map" in reason


def test_the_environment_overrides_the_config(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    mode.write_read_engine(vault, "rust")
    monkeypatch.setenv(mode.READ_ENGINE_ENV, "oracle")
    assert mode.read_engine_setting(vault) == ("oracle", None)
    monkeypatch.setenv(mode.READ_ENGINE_ENV, "python")
    assert mode.read_engine_setting(vault) == ("python", None)
    monkeypatch.setenv(mode.READ_ENGINE_ENV, "turbo")
    engine, reason = mode.read_engine_setting(vault)
    assert engine == "python" and reason and "turbo" in reason


def test_a_changed_config_takes_effect_without_a_restart(tmp_path):
    vault = _vault(tmp_path)
    assert mode.read_engine_setting(vault)[0] == "python"
    mode.write_read_engine(vault, "oracle")
    assert mode.read_engine_setting(vault)[0] == "oracle"
    mode.write_read_engine(vault, "python")
    assert mode.read_engine_setting(vault)[0] == "python"


def test_the_setting_is_read_once_until_the_file_changes(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    mode.write_read_engine(vault, "oracle")
    reads = []
    real = mode.read_config
    monkeypatch.setattr(mode, "read_config", lambda: reads.append(1) or real())
    for _ in range(5):
        assert mode.read_engine_setting(vault)[0] == "oracle"
    assert len(reads) == 1


def test_an_unknown_engine_is_refused_at_write(tmp_path):
    with pytest.raises(ValueError):
        mode.write_read_engine(_vault(tmp_path), "turbo")


# --------------------------------------------------------------------------------------------------------------- #
# Python's pass-through (task 1.2)
# --------------------------------------------------------------------------------------------------------------- #


def _pad(values: list[float]) -> np.ndarray:
    out = np.zeros(embeddings.VECTOR_DIM, dtype=np.float32)
    out[: len(values)] = values
    return out / float(np.linalg.norm(out))


def _seeded_index(vault: Path):
    seed = embeddings.EmbeddingIndex(vault)
    rows = {
        "a.md": ([1.0, 0.0], [0.0, 1.0]),
        "b.md": ([0.8, 0.6],),
        "c.md": ([0.0, 1.0], [0.6, 0.8], [0.7, 0.7]),
    }
    for index, (rel, vectors) in enumerate(rows.items()):
        matrix = np.stack([np.pad(np.asarray(v, dtype=np.float32), (0, embeddings.VECTOR_DIM - 2)) for v in vectors])
        seed.upsert_file(rel, [f"{rel} chunk {n}" for n in range(len(vectors))], matrix, float(index + 1))
    return embeddings.get_embedding_index(vault)


def test_every_vector_operation_answers_as_the_index_answers_directly(tmp_path):
    vault = _vault(tmp_path)
    index = _seeded_index(vault)
    engine = read_engine.engine_for(vault)
    assert engine.name == "python"
    assert engine.vector_index(vault) is index
    assert engine.peek_vector_index(vault) is index
    query = _pad([1.0, 0.3])
    allowed = {"a.md", "c.md"}

    direct_incomplete, via_incomplete = [], []
    direct_population, via_population = [], []
    assert engine.select_chunks(
        index, query, 3, allowed_paths=allowed, incomplete_out=via_incomplete, population_out=via_population,
    ) == index.select_chunks(
        query, k=3, allowed_paths=allowed, incomplete_out=direct_incomplete, population_out=direct_population,
    )
    assert via_incomplete == direct_incomplete
    assert [p.tolist() for p in via_population] == [p.tolist() for p in direct_population]
    assert engine.search(index, query, 2) == index.search(query, k=2)
    assert engine.best_chunks(index, query, ["a.md", "b.md"], floor="released_pages") == index.best_chunks(
        query, ["a.md", "b.md"], floor="released_pages",
    )
    batch = np.stack([query, _pad([0.0, 1.0])])
    assert engine.search_many(index, batch, 2, admits=lambda path: path != "b.md") == index.search_many(
        batch, 2, admits=lambda path: path != "b.md",
    )
    metadata, matrix, stale = engine.vectors(index, managed=False)
    direct_metadata, direct_matrix = index.all_vectors()
    assert metadata == direct_metadata and np.array_equal(matrix, direct_matrix) and not stale


def test_the_dense_reading_scores_the_matrix_it_pinned(tmp_path):
    vault = _vault(tmp_path)
    index = _seeded_index(vault)
    index.all_vectors()  # a resident matrix serves the reading
    engine = read_engine.engine_for(vault)
    outcome = engine.dense_reading(vault, managed=False)
    assert outcome.state == "ready" and outcome.reading is not None
    reading = outcome.reading
    query = _pad([1.0, 0.3])
    assert reading.accepts(query)
    reading.bind(query, 1.0)
    allowed = {"a.md", "c.md"}
    similarities, state = reading.allowed_scores(allowed)
    metadata, matrix = index.all_vectors()
    rows = [position for position, (path, _chunk) in enumerate(metadata) if path in allowed]
    assert state == "ready"
    assert np.array_equal(similarities, (matrix @ query)[rows])
    assert reading.ranked(None) == {}
    best = reading.ranked(float(similarities.min()))
    assert set(best) == allowed
    outside = reading.outside(float((matrix @ query).min()), allowed)
    assert [path for path, _score, _ref in outside] == ["b.md"]


def test_a_dense_reading_of_a_vault_with_no_index_says_why(tmp_path):
    engine = read_engine.engine_for(_vault(tmp_path))
    assert engine.dense_reading(_vault(tmp_path / "other"), managed=False).state == "off"
    assert engine.dense_reading(_vault(tmp_path / "again"), managed=True).state == "lane_failed"


def test_the_clip_operations_answer_as_the_index_answers_directly(tmp_path):
    vault = _vault(tmp_path)
    clip = embeddings.get_clip_index(vault)
    for number, name in enumerate(("a.png", "b.png", "c.png")):
        vector = np.zeros(embeddings.CLIP_DIM, dtype=np.float32)
        vector[number] = 1.0
        clip.upsert(name, vector, float(number + 1))
    engine = read_engine.engine_for(vault)
    assert engine.clip_index(vault) is clip
    assert engine.clip_paths(clip) == clip.all_vectors()[0]
    query = np.zeros(embeddings.CLIP_DIM, dtype=np.float32)
    query[0] = 1.0
    assert engine.search(clip, query, 2) == clip.search(query, k=2)
    kwargs = {"allowed_paths": {"a.png", "b.png"}, "alpha": 0.0, "min_population": 2}
    assert engine.clip_search_above_chance(clip, query, 2, **kwargs) == clip.search_above_chance(query, k=2, **kwargs)


@needs_fts
@pytest.mark.parametrize("seed", [0, 3])
def test_the_lexical_admitted_ranking_is_the_same_through_the_python_and_the_recording_engine(
    tmp_path, monkeypatch, seed
):
    root = tmp_path / "vault"
    paths = _random_vault(root, seed, pages=30)
    admitted = set(paths[::2])
    plain = {kind: _admitted_ranking(root, admitted, query, 10, required) for kind, query, required in QUERIES}
    monkeypatch.setenv(read_engine.RECORD_ENV, str(tmp_path / "tape"))
    read_engine.reset_for_tests()
    recorded = {kind: _admitted_ranking(root, admitted, query, 10, required) for kind, query, required in QUERIES}
    assert recorded == plain


# --------------------------------------------------------------------------------------------------------------- #
# The oracle (task 1.3)
# --------------------------------------------------------------------------------------------------------------- #


def _record(monkeypatch, tape: Path) -> None:
    monkeypatch.setenv(read_engine.RECORD_ENV, str(tape))
    read_engine.reset_for_tests()


def _replay(monkeypatch, tape: Path) -> None:
    monkeypatch.delenv(read_engine.RECORD_ENV, raising=False)
    monkeypatch.setenv(read_engine.REPLAY_ENV, str(tape))
    monkeypatch.setenv(mode.READ_ENGINE_ENV, "oracle")
    _managed(monkeypatch)
    read_engine.reset_for_tests()


def test_the_oracle_replays_what_a_python_run_recorded_and_never_asks_the_index(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    index = _seeded_index(vault)
    query, other = _pad([1.0, 0.3]), _pad([0.1, 1.0])
    tape = tmp_path / "tape"

    _record(monkeypatch, tape)
    recorder = read_engine.engine_for(vault)
    assert recorder.name == "python"
    incomplete, population = [], []
    recorded = recorder.select_chunks(
        index, query, 3, allowed_paths={"a.md", "c.md"}, incomplete_out=incomplete, population_out=population,
    )
    recorded_best = recorder.best_chunks(index, query, ["a.md"], floor="released_pages")
    assert recorded
    read_engine.reset_for_tests()  # closes the tape

    _replay(monkeypatch, tape)
    oracle = read_engine.engine_for(vault)
    assert oracle.name == "oracle"

    def refuse(*args, **kwargs):
        raise AssertionError("a replayed answer must not read the index")

    replay_incomplete, replay_population = [], []
    with monkeypatch.context() as patch:
        patch.setattr(index, "select_chunks", refuse)
        patch.setattr(index, "best_chunks", refuse)
        replayed = oracle.select_chunks(
            index, query, 3, allowed_paths={"a.md", "c.md"}, incomplete_out=replay_incomplete,
            population_out=replay_population,
        )
        replayed_best = oracle.best_chunks(index, query, ["a.md"], floor="released_pages")
    assert replayed == recorded
    assert replay_incomplete == incomplete
    assert [p.tolist() for p in replay_population] == [p.tolist() for p in population]
    assert replayed_best == recorded_best
    # The answer's chunk references name the live index that this read holds, as a normal answer's do.
    assert all(hit[2].proof.index is index for hit in replayed if hasattr(hit[2], "proof"))

    report = oracle.report()["operations"]
    assert report["select_chunks"] == {"hit": 1}
    assert report["best_chunks"] == {"hit": 1}

    # A query the tape lacks falls back to Python, and the miss is counted.
    _replay(monkeypatch, tape)
    oracle = read_engine.engine_for(vault)
    missed = oracle.select_chunks(index, other, 3)
    assert missed == index.select_chunks(other, k=3)
    assert oracle.report()["operations"]["select_chunks"] == {"miss": 1}


@needs_fts
def test_a_replay_keeps_answering_after_a_save_lands(tmp_path, monkeypatch):
    """The key names the query, never the snapshot: a save between record and replay does not make a miss."""
    root = tmp_path / "vault"
    paths = _random_vault(root, 1, pages=30)
    admitted = set(paths)
    tape = tmp_path / "tape"
    _record(monkeypatch, tape)
    recorded = {kind: _admitted_ranking(root, admitted, query, 5, required) for kind, query, required in QUERIES}
    read_engine.reset_for_tests()

    # A new page lands, which moves the corpus fingerprint and the admitted set's digest.
    (root / "Knowledge Base/Notes/late.md").write_text(
        "---\ntype: insight\ntitle: late\n---\n# late\n\nharbor lantern river obsidian\n", encoding="utf-8",
    )
    lexstore.ensure_fresh(root)

    _replay(monkeypatch, tape)
    replayed = {kind: _admitted_ranking(root, admitted, query, 5, required) for kind, query, required in QUERIES}
    assert replayed == recorded
    operations = read_engine.engine_for(root).report()["operations"]
    assert operations["admitted_rank"].get("miss", 0) == 0
    assert operations["admitted_rank"]["hit"] >= len(QUERIES)


def test_a_one_shot_process_never_replays(tmp_path, monkeypatch):
    vault = _vault(tmp_path)
    _record(monkeypatch, tmp_path / "tape")
    read_engine.engine_for(vault)  # starts a tape
    read_engine.reset_for_tests()
    _replay(monkeypatch, tmp_path / "tape")
    _managed(monkeypatch, False)
    assert read_engine.engine_for(vault).name == "python"

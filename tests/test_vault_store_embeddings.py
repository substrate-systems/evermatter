"""A store-mode vault's vectors: computed after commit from the store's bytes, stamped, and gated.

OpenSpec make-vault-store-canonical, task 6.1. The vault is the migration suite's generated
vault, moved into store mode by ``store-mode migrate``; the writer is a real store writer on the
migrated store. The encoder is a deterministic hash of the words of a text, so nothing downloads a
model. The drain runs here by direct calls, as the semantic drain's turn calls it. The interpreter
that dies in the resume case is a real child process, killed by the operating system.
"""

from __future__ import annotations

import hashlib
import logging
import multiprocessing
import os
import sqlite3
import threading
import time
import zlib
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import test_vault_store_migration as migration
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from hard_kill import KILLED, kill_self
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, BETA

from evermatter import (
    embedding_index,
    embeddings,
    find,
    find_candidates,
    foreground_priority,
    freshness,
    index_paths,
    lexstore,
    memory_refs,
    picture_terms,
    readiness,
    recall_migration,
    recall_space,
    runtime_resources,
    semantic_drain,
    semantic_index,
    semantic_segments,
    warmup,
)
from evermatter import vault as vault_module
from evermatter.embedding_index import (
    COVERAGE_PREFIX,
    PARKED_ATTEMPTS,
    STORE_CURSOR_REVISION,
    STORE_CURSOR_SEQ,
    EmbeddingIndex,
    StoreRecord,
    StoreStamp,
)
from evermatter.ranking_config import DEFAULT_RANKING
from evermatter.vault_store import mode, read, rederive, vectors, write

# The store-mode vault and its writer are that suite's fixtures; a name here is how pytest finds
# them.
vault = migration.vault
stored = read_write.stored
writer = read_write.writer
put = read_write.put
served = write_path.served

MOVED = "Knowledge Base/Notes/Moved.md"
HARBOUR = (
    b"---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\n"
    b"The lighthouse keeper now answers the harbour pilot.\n"
)
POISON = "---\ntitle: Alpha\n---\n# Alpha\n\nPoisoned projection about a volcano observatory.\n"


class Encoder:
    """Hashes each word of a text into the vector, so texts that share words score alike.

    ``texts`` records every text that reached the model, which is how a case sees what was encoded
    and what was reused.
    """

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.refuse: str | None = None

    def __call__(self, texts: list[str], *, is_query: bool = False) -> np.ndarray:
        self.texts.extend(texts)
        out = np.zeros((len(texts), embeddings.VECTOR_DIM), dtype=np.float32)
        for row, text in enumerate(texts):
            if self.refuse is not None and self.refuse in text:
                raise RuntimeError("the encoder refused this text")
            for word in text.lower().split():
                out[row, zlib.crc32(word.encode()) % embeddings.VECTOR_DIM] += 1.0
            out[row] /= max(float(np.linalg.norm(out[row])), 1.0)
        return out


def install_encoder(monkeypatch) -> Encoder:
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "_IMPORT_FAILED", False)
    model = SimpleNamespace(texts_fit=lambda _texts: True)
    monkeypatch.setattr(embeddings, "_MODEL", model)
    monkeypatch.setattr(embeddings, "get_model", lambda: model)
    readiness.reset()
    encoder = Encoder()
    monkeypatch.setattr(embeddings, "embed_texts", encoder)
    return encoder


@pytest.fixture
def encoder(monkeypatch):
    yield install_encoder(monkeypatch)
    readiness.reset()


def catch_up(root, **limits):
    """Drain until the sidecar is level with the store, and say what the calls did together."""
    total = {"embedded": 0, "purged": 0, "owed": 0}
    for _ in range(50):
        drained = vectors.drain(root, **limits)
        assert drained.blocked is None
        for name in total:
            total[name] += getattr(drained, name)
        if not drained.more:
            return SimpleNamespace(**total)
    raise AssertionError("the drain never reached the end of the store")


def index_of(root) -> EmbeddingIndex:
    return embeddings.get_embedding_index(root)


def hit_paths(root, query: str) -> list[str]:
    """The pages whose chunks the vector lane returns for `query`, best first."""
    hits = index_of(root).search(Encoder()([query], is_query=True)[0], 50)
    return list(dict.fromkeys(path for path, _chunk, _text, _score in hits))


def chunk_texts(root, rel: str) -> list[str]:
    with closing(sqlite3.connect(index_of(root).path)) as database:
        return [
            text
            for (text,) in database.execute(
                "SELECT chunk_text FROM chunks WHERE file_path = ? ORDER BY chunk_idx", (rel,)
            )
        ]


def sidecar_state(root):
    """The chunk rows, the unit-row counts and the stamps: what a resumed drain must reproduce."""
    with closing(sqlite3.connect(index_of(root).path)) as database:
        return (
            database.execute(
                "SELECT file_path, chunk_idx, chunk_text, vector, file_mtime"
                " FROM chunks ORDER BY 1, 2"
            ).fetchall(),
            database.execute(
                "SELECT parent_path, COUNT(*) FROM semantic_unit_vectors GROUP BY 1 ORDER BY 1"
            ).fetchall(),
            database.execute(
                "SELECT file_path, sha256, revision, owed FROM store_page_vectors ORDER BY 1"
            ).fetchall(),
        )


def stored_sha(root, rel: str) -> str:
    with read.snapshot(root) as view:
        return view.page_meta(rel).sha256


def commit(writer_, body: bytes, rel: str = ALPHA) -> int:
    return write.commit(writer_, put(rel, body)).revision


def test_a_committed_edit_is_embedded_from_the_store_and_stamped_with_its_hash_and_revision(
    stored, writer, encoder
):
    """Vector rows that do not say which bytes they came from: a reader cannot tell a current page
    from a stale one, and the revision shows nothing about how far the drain has caught up."""
    catch_up(stored)
    commit(writer, HARBOUR)
    # The revision that the drain reads the page at: the commit's, or a later derivation's.
    revision = read.current_revision(stored)

    drained = catch_up(stored)

    stamp = index_of(stored).store_stamps([ALPHA])[ALPHA]
    assert (stamp.sha256, stamp.revision, stamp.owed) == (
        hashlib.sha256(HARBOUR).hexdigest(),
        revision,
        False,
    )
    assert drained.embedded == 1, "only the edited page needed new rows"
    assert any("harbour pilot" in text for text in chunk_texts(stored, ALPHA))


def test_the_first_pass_stamps_every_embeddable_page_once_and_then_goes_quiet(stored, encoder):
    """A first pass that leaves pages without a stamp (never served) or that embeds the vault again
    on every turn."""
    first = catch_up(stored)
    encoded_by_first_pass = len(encoder.texts)
    second = catch_up(stored)

    stamps = index_of(stored).store_stamps()
    assert ALPHA in stamps and BETA in stamps
    assert all(
        stamp.sha256 == stored_sha(stored, rel) and not stamp.owed for rel, stamp in stamps.items()
    )
    assert index_of(stored).store_cursor() is not None
    assert first.embedded == len(stamps) and encoded_by_first_pass > 0
    assert (second.embedded, second.purged, len(encoder.texts)) == (0, 0, encoded_by_first_pass)


@pytest.mark.parametrize("drained_first", [False, True], ids=["empty-sidecar", "stamped-sidecar"])
def test_a_restored_store_mode_vault_embeds_each_page_once_in_one_sidecar(
    stored, encoder, monkeypatch, drained_first
):
    # Defect: the recall job planned an initial build of its own beside the drain, so a restored vault was embedded
    # twice at the same time. It did so too when the drain had finished, because no pointer named the sidecar.
    monkeypatch.setattr(recall_migration, "_embedding_skip_reason", lambda: None)
    monkeypatch.setattr(
        recall_migration, "_target_identity", lambda: recall_space.current_identity(embeddings.VECTOR_DIM)
    )
    if drained_first:
        catch_up(stored)
    assert recall_migration.run(stored, threading.Event()) == "current"
    catch_up(stored)
    with sqlite3.connect(index_of(stored).path) as sidecar:
        # Counted against the rows, not for repeats: two pages may hold the same text.
        rows = sum(
            sidecar.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in ("chunks", "semantic_unit_vectors")
        )
    assert encoder.texts and len(encoder.texts) == rows
    sidecars = [path.name for path in index_of(stored).path.parent.glob("*embeddings*.sqlite")]
    assert sidecars == [index_of(stored).path.name]
    assert index_paths.active_sidecar_name(stored) is None


def test_recall_is_marked_partly_covered_until_the_drain_has_seen_every_page(stored, encoder):
    def degraded() -> list[str]:
        out: list[str] = []
        find.find(stored, query="harbour pilot", mode="vector", graph=False, rerank=False, degraded_out=out)
        return out

    assert recall_migration.coverage_unchecked(stored)
    vectors.drain(stored, pages=1)
    assert recall_migration.coverage_unchecked(stored) and "embeddings" in degraded()
    catch_up(stored)
    assert not recall_migration.coverage_unchecked(stored) and "embeddings" not in degraded()


def test_the_recall_job_embeds_the_files_that_the_store_does_not_own_and_leaves_the_drains_rows(
    stored, encoder, monkeypatch
):
    # Defect: with the drain as the only builder, a file outside the store never got a vector after a restore.
    monkeypatch.setattr(recall_migration, "_embedding_skip_reason", lambda: None)
    monkeypatch.setattr(
        recall_migration, "_target_identity", lambda: recall_space.current_identity(embeddings.VECTOR_DIM)
    )
    monkeypatch.setenv("EVERMATTER_INDEX_SCOPE", "vault")
    outside = stored / "Elsewhere" / "Outside.md"
    outside.parent.mkdir()
    outside.write_text("---\ntitle: Outside\n---\n# Outside\n\nA lantern outside the store.\n", encoding="utf-8")
    recall_migration.will_start(stored)
    catch_up(stored)
    drained = sidecar_state(stored)
    assert recall_migration.coverage_unchecked(stored), "the file outside the store has no vector yet"

    assert recall_migration.run(stored, threading.Event()) == "current"

    assert not recall_migration.coverage_unchecked(stored)
    assert any("lantern" in text for text in chunk_texts(stored, "Elsewhere/Outside.md"))
    before = len(encoder.texts)
    outside.unlink()
    find.clear_cache()
    assert recall_migration.run(stored, threading.Event()) == "current"
    assert len(encoder.texts) == before
    after = sidecar_state(stored)
    assert tuple([row for row in rows if vectors.owned(row[0])] for rows in after) == drained
    others = {row[0] for row in after[0] if not vectors.owned(row[0])}
    assert others and all(rel.endswith("/_collection.md") for rel in others)


def test_the_recall_job_encodes_only_the_new_text_of_a_changed_file_outside_the_store(stored, encoder, monkeypatch):
    # Defect: one new line in a long log had all of its texts encoded again at the next start.
    monkeypatch.setattr(recall_migration, "_embedding_skip_reason", lambda: None)
    monkeypatch.setattr(
        recall_migration, "_target_identity", lambda: recall_space.current_identity(embeddings.VECTOR_DIM)
    )
    monkeypatch.setenv("EVERMATTER_INDEX_SCOPE", "vault")
    outside = stored / "Elsewhere" / "Outside.md"
    outside.parent.mkdir()
    sections = [f"## Entry {n}\n\n{f'A lantern of lot {n} hangs by the harbour gate. ' * 40}\n" for n in range(6)]
    outside.write_text("---\ntitle: Outside\n---\n# Outside\n\n" + "\n".join(sections), encoding="utf-8")
    catch_up(stored)
    assert recall_migration.run(stored, threading.Event()) == "current"
    held = chunk_texts(stored, "Elsewhere/Outside.md")
    assert len(held) > 3
    before = len(encoder.texts)

    with outside.open("a", encoding="utf-8") as log:
        log.write("\n## Entry 6\n\nA new buoy was moored today.\n")
    os.utime(outside, (outside.stat().st_atime, outside.stat().st_mtime + 5))
    find.clear_cache()
    assert recall_migration.run(stored, threading.Event()) == "current"

    encoded, now = encoder.texts[before:], chunk_texts(stored, "Elsewhere/Outside.md")
    assert any("buoy" in text for text in now)
    assert encoded and not set(encoded) & set(held)


def test_a_recall_job_planned_on_an_empty_sidecar_goes_on_when_the_drain_writes_first(stored, encoder):
    # Defect: the plan of an empty sidecar names no encoder, and the job stopped on it once the drain had written.
    plan = recall_migration.MigrationPlan(None, None, index_of(stored).path)
    catch_up(stored)
    finished, _encoded = recall_migration._pass(stored, plan, should_stop=lambda: False, skip=vectors.owned)
    assert finished


@pytest.mark.parametrize("ends, marked", [("failed", True), ("disabled", False)])
def test_a_failed_recall_job_keeps_the_mark_and_a_switched_off_one_does_not(stored, encoder, monkeypatch, ends, marked):
    # Defect: a job that stopped on an error cleared the mark, although files outside the store had no vectors.
    monkeypatch.setattr(recall_migration, "_embedding_skip_reason", lambda: None)
    monkeypatch.setattr(
        recall_migration, "_target_identity", lambda: recall_space.current_identity(embeddings.VECTOR_DIM)
    )
    catch_up(stored)
    if ends == "failed":
        monkeypatch.setattr(recall_migration, "_pass", lambda *args, **kwargs: 1 / 0)
    else:
        monkeypatch.setenv("EVERMATTER_RECALL_REEMBED", "off")
    recall_migration.will_start(stored)

    recall_migration._run_logged(stored, threading.Event())

    assert recall_migration.status(stored)["state"] == ends
    assert recall_migration.coverage_unchecked(stored) is marked


def test_recall_stays_marked_while_the_drain_owes_a_backlog_but_not_for_a_few_failing_pages(stored, writer, encoder):
    for number in range(vectors.OWED_RETRIES_PER_TURN + 1):
        commit(writer, note(f"P{number}", "refused text"), f"Knowledge Base/Notes/P{number}.md")
    encoder.refuse = "refused"
    catch_up(stored)
    assert recall_migration.coverage_unchecked(stored)
    index_of(stored).purge_paths_if_present(["Knowledge Base/Notes/P0.md"])
    assert not recall_migration.coverage_unchecked(stored)


def test_before_the_drain_runs_the_vector_lane_leaves_out_the_edited_page_and_lexical_find_keeps_it(
    stored, writer, encoder
):
    """A stale vector served for bytes that the page no longer holds, or a page that disappears from
    find altogether because its vectors lag."""
    catch_up(stored)
    assert ALPHA in hit_paths(stored, "lighthouse keeper tide")
    commit(writer, HARBOUR)

    assert ALPHA not in hit_paths(stored, "lighthouse keeper tide")
    assert BETA in hit_paths(stored, "lighthouse keeper tide"), "the pages that did not change stay"
    # "harbour pilot" is only in the edited bytes: a lexical lane that reads the old page misses it.
    found = find.find(stored, query="harbour pilot", limit=15, graph=False, rerank=False)
    assert ALPHA in [hit.path for hit in found], "find keeps the edited page through its lexical lane"

    catch_up(stored)
    assert ALPHA in hit_paths(stored, "lighthouse keeper harbour pilot")


def test_the_drain_embeds_the_stored_bytes_when_the_projected_markdown_is_poisoned(
    stored, writer, encoder
):
    """A drain that reads the projection, which lags the store and which an outside edit can change,
    so the vectors describe text that the store does not hold."""
    catch_up(stored)
    commit(writer, HARBOUR)
    (stored / ALPHA).write_text(POISON)

    catch_up(stored)

    assert any("harbour pilot" in text for text in chunk_texts(stored, ALPHA))
    assert not any("volcano" in text for text in encoder.texts)
    assert (
        index_of(stored).store_stamps([ALPHA])[ALPHA].sha256 == hashlib.sha256(HARBOUR).hexdigest()
    )


def test_a_deleted_page_loses_its_vectors_and_its_stamp(stored, writer, encoder):
    """A deleted page that stays in the vector lane, so find returns a page that is not there."""
    catch_up(stored)
    assert chunk_texts(stored, BETA)
    write.commit(
        writer, write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(BETA),))
    )

    drained = catch_up(stored)

    assert drained.purged == 1
    assert chunk_texts(stored, BETA) == []
    assert BETA not in index_of(stored).store_stamps()
    assert BETA not in hit_paths(stored, "lighthouse keeper tide")


def test_recovery_timing_excludes_the_review_intent_but_rejects_an_unrelated_commit(stored, writer, encoder):
    """The recovery door records a review intent in its own revision before moving both paths."""
    from test_store_mode_rehearsal_preflight import rehearsal

    from evermatter import relation_review
    from evermatter.collection_store import connection

    prepared = relation_review.lifecycle_prepared_path(stored, "c358aa35-7e66-4a07-9d65-bd4b68a72b3a")
    rel = prepared.relative_to(stored).as_posix()
    catch_up(stored)
    with closing(sqlite3.connect(connection.store_path(stored))) as store, closing(
        sqlite3.connect(index_of(stored).path)
    ) as side:
        observer = rehearsal.DrainProbe(store, side, MOVED, 0, time.monotonic(), rel)
        observer.head = observer.audit_head()
        commit(writer, b"{}", rel)
        assert not observer.poll({}) and observer.commit is None
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "restore", moves=(write.PageMove(BETA, MOVED),)))
        assert not observer.poll({}) and observer.commit is not None
        catch_up(stored)
        sample = {}
        assert observer.poll(sample) and sample["vector_interval"]
        other = rehearsal.DrainProbe(store, side, MOVED, observer.head, time.monotonic(), rel)
        commit(writer, HARBOUR)
        with pytest.raises(ValueError, match="one revision"):
            other.poll({})


def test_a_moved_page_takes_its_vectors_to_the_new_path_without_a_model_call(
    stored, writer, encoder
):
    """A move that leaves the old path's vectors behind or encodes the page again, so each rename
    costs the model the whole page and find returns a path that no longer exists."""
    catch_up(stored)
    old_texts = chunk_texts(stored, BETA)
    seen = len(encoder.texts)
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "tidy", moves=(write.PageMove(BETA, MOVED),)),
    )

    catch_up(stored)

    assert chunk_texts(stored, BETA) == []
    assert chunk_texts(stored, MOVED) == old_texts
    stamps = index_of(stored).store_stamps()
    assert BETA not in stamps and stamps[MOVED].sha256 == stored_sha(stored, MOVED)
    assert len(encoder.texts) == seen, "the new path reused the old path's vectors by text"


def test_a_page_whose_encode_fails_is_withheld_then_retried_once_the_encoder_recovers(
    stored, writer, encoder
):
    """A failed page that the cursor skips for good (never searchable by meaning), or one that the
    reader serves from rows that no longer match its bytes."""
    catch_up(stored)
    commit(writer, HARBOUR)
    encoder.refuse = "harbour"

    first = catch_up(stored)

    assert first.owed == 1
    assert index_of(stored).store_stamps([ALPHA])[ALPHA].owed
    assert ALPHA not in hit_paths(stored, "lighthouse keeper tide"), "the old rows are withheld"
    assert index_of(stored).store_cursor() is not None, (
        "one failed page does not hold the rest back"
    )

    encoder.refuse = None
    catch_up(stored)
    assert not index_of(stored).store_stamps([ALPHA])[ALPHA].owed
    assert ALPHA in hit_paths(stored, "lighthouse keeper harbour pilot")


def test_a_page_too_large_to_embed_is_not_retried_until_it_changes(stored, writer, encoder, monkeypatch):
    """An owed page is retried on every idle turn, and each retry loads the model: a page that can
    never fit the preparation budget would keep the model loaded and fail the same way for ever.
    It must still read as failed, or the source inventory would show it as merely unknown."""
    catch_up(stored)
    real = embeddings.parent_rows_from_source
    tried: list[str] = []

    def over_budget(root, index, rel, body, **kwargs):
        if b"harbour" in body:
            tried.append(rel)
            raise runtime_resources.PreparationBudgetExceeded("semantic preparation budget exceeded")
        return real(root, index, rel, body, **kwargs)

    monkeypatch.setattr(embeddings, "parent_rows_from_source", over_budget)
    commit(writer, HARBOUR)

    assert catch_up(stored).owed == 1
    assert index_of(stored).store_stamps([ALPHA])[ALPHA].owed, "the failure stays visible"
    assert index_of(stored).store_owed_paths(4) == [], "the retry turn skips it"
    catch_up(stored)
    assert tried == [ALPHA], "the same bytes are not tried again"

    commit(writer, HARBOUR + b"\nA new line.\n")
    catch_up(stored)
    assert tried == [ALPHA, ALPHA], "changed bytes are tried again"


def timed_transcript(lines: int, last: str = "the pilot thanks the crew") -> bytes:
    """An audio page with one time-stamped line every five seconds, and `last` as its final line."""
    spoken = [f"the pilot reads mark {number} of the harbour chart aloud" for number in range(lines - 1)] + [last]
    stamped = "\n".join(
        f"[{semantic_segments.format_ts(number * 5)}] {text}" for number, text in enumerate(spoken)
    )
    return f"---\ntitle: Alpha\nmedia_type: audio\n---\n# Alpha\n\n## Extracted text\n\n{stamped}\n".encode()


#: More lines than the budget holds two vectors each for, and few enough to be read and cut inside it.
LONG_TRANSCRIPT = 2_000
#: More lines than the budget holds even without a vector for each.
ENDLESS_TRANSCRIPT = 8_000


def attempts_of(root, rel: str) -> int:
    with closing(sqlite3.connect(index_of(root).path)) as database:
        return database.execute(
            "SELECT attempts FROM store_page_vectors WHERE file_path = ?", (rel,)
        ).fetchone()[0]


def count_attempts(monkeypatch) -> list[str]:
    """The pages whose rows the drain tried to prepare, in order."""
    real = embeddings.parent_rows_from_source
    tried: list[str] = []

    def counted(root, index, rel, body, **kwargs):
        tried.append(rel)
        return real(root, index, rel, body, **kwargs)

    monkeypatch.setattr(embeddings, "parent_rows_from_source", counted)
    return tried


def park_as_an_older_build(root, writer_, body: bytes) -> None:
    """ALPHA with these bytes, given up on by a build from before the parking rules."""
    with pytest.MonkeyPatch.context() as older:

        def refuse(*_arguments, **_keywords):
            raise runtime_resources.PreparationBudgetExceeded("semantic preparation budget exceeded")

        older.setattr(embeddings, "parent_rows_from_source", refuse)
        commit(writer_, body)
        assert catch_up(root).owed == 1
    sidecar_execute(
        root, "UPDATE store_page_vectors SET attempts = ? WHERE file_path = ?", PARKED_ATTEMPTS, ALPHA
    )


def test_a_long_timed_transcript_is_found_by_meaning_inside_the_preparation_budget(
    stored, writer, encoder, monkeypatch
):
    """A budget charged for two vectors per line refuses a transcript whose real chunks fit it many
    times over, so a long recording is never found by what was said in it."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    windows: list[int] = []

    def counted(texts, *, is_query=False):
        if not any("[" in text for text in texts):  # only the chunks carry timestamps
            windows.append(len(texts))
        return encoder(texts, is_query=is_query)

    monkeypatch.setattr(embeddings, "embed_texts", counted)
    monkeypatch.setattr(runtime_resources, "_preparation_peak", 0)
    commit(writer, timed_transcript(LONG_TRANSCRIPT, last="a volcano observatory opens in spring"))

    drained = catch_up(stored)

    assert (drained.embedded, drained.owed) == (1, 0)
    segments = [text for text in chunk_texts(stored, ALPHA) if "[" in text]
    assert len(segments) > 1
    assert all(semantic_segments.TIMED_LINE_RE.match(text.split("\n\n", 1)[1].splitlines()[0]) for text in segments)
    spoken = [" ".join(line.text for line in semantic_segments.parse_timed_lines(text)) for text in segments]
    assert max(len(text.split()) for text in spoken) <= embeddings.MAX_WORDS_PER_CHUNK
    assert "\n".join(text.split("\n\n", 1)[1] for text in segments).count("\n") == LONG_TRANSCRIPT - 1, (
        "every line is in one chunk"
    )
    hits = index_of(stored).search(Encoder()(["volcano observatory opens spring"], is_query=True)[0], 50)
    best = next(text for path, _chunk, text, _score in hits if path == ALPHA)
    assert "volcano observatory" in best
    assert sum(windows) >= LONG_TRANSCRIPT, "its topics were scored"
    assert max(windows) <= semantic_segments.TOPIC_BATCH_GAPS + semantic_segments.WINDOW_LINES
    status = runtime_resources.semantic_preparation_status()
    assert 0 < status["peak_reserved_bytes"] <= status["budget_bytes"] - status["small_reserve_bytes"]
    assert status["reserved_bytes"] == 0


def test_a_page_that_an_older_build_parked_gets_its_vectors_after_the_update(
    stored, writer, encoder, monkeypatch
):
    """A parked page waits for changed bytes, and a finished recording never changes: without a new
    attempt, the update that can index it would leave it out for good."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    park_as_an_older_build(stored, writer, timed_transcript(LONG_TRANSCRIPT))
    tried = count_attempts(monkeypatch)

    assert catch_up(stored).embedded == 1
    catch_up(stored)

    assert tried == [ALPHA]
    stamp = index_of(stored).store_stamps([ALPHA])[ALPHA]
    assert (stamp.owed, stamp.sha256) == (False, stored_sha(stored, ALPHA))
    assert ALPHA in hit_paths(stored, "harbour chart")


def test_a_parked_page_that_still_does_not_fit_is_tried_once_per_update_and_after_a_rollback(
    stored, writer, encoder, monkeypatch
):
    """A retry at each turn or each start would load the model for a page that can never fit. A
    marker that the older build does not know would hide what that build parks after a rollback."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    park_as_an_older_build(stored, writer, timed_transcript(ENDLESS_TRANSCRIPT))
    tried = count_attempts(monkeypatch)

    assert catch_up(stored).owed == 1
    catch_up(stored)
    embeddings.clear_embedding_indexes()  # as a restart: only the sidecar says what was tried
    catch_up(stored)

    assert tried == [ALPHA]
    assert index_of(stored).store_stamps([ALPHA])[ALPHA].owed, "the failure stays visible"
    assert attempts_of(stored, ALPHA) > PARKED_ATTEMPTS, "an older build reads it as parked too"

    # The older build is back and parks the page by its own count; then the update returns.
    sidecar_execute(
        stored, "UPDATE store_page_vectors SET attempts = ? WHERE file_path = ?", PARKED_ATTEMPTS, ALPHA
    )
    catch_up(stored)
    catch_up(stored)
    assert tried == [ALPHA, ALPHA]


def test_a_parked_page_whose_retry_fails_for_another_reason_is_an_ordinary_failed_page(
    stored, writer, encoder, monkeypatch
):
    """A failure that keeps the parked count puts the page behind every other failed page for good,
    and one that parks it again ends its only retry on a fault that passes."""
    catch_up(stored)
    park_as_an_older_build(stored, writer, HARBOUR)
    encoder.refuse = "harbour"

    assert vectors.drain(stored).owed == 1
    assert attempts_of(stored, ALPHA) == 1

    encoder.refuse = None
    catch_up(stored)
    assert not index_of(stored).store_stamps([ALPHA])[ALPHA].owed


def test_pages_that_always_fail_do_not_keep_a_parked_page_from_its_retry(stored, encoder):
    """A turn takes a few owed pages, least tried first. By its stored count a parked page comes last."""
    catch_up(stored)
    index = index_of(stored)
    failing = [f"Knowledge Base/Notes/Failing {number}.md" for number in range(vectors.OWED_RETRIES_PER_TURN)]
    index.record_store_stamps({rel: StoreStamp("a", 1, owed=True) for rel in (*failing, MOVED)})
    sidecar_execute(stored, "UPDATE store_page_vectors SET attempts = 7 WHERE owed = 1")
    sidecar_execute(
        stored, "UPDATE store_page_vectors SET attempts = ? WHERE file_path = ?", PARKED_ATTEMPTS, MOVED
    )

    assert index.store_owed_paths(vectors.OWED_RETRIES_PER_TURN)[0] == MOVED


def test_rows_that_a_foreign_writer_rewrote_are_withheld_even_though_the_cursor_passed_them(
    stored, encoder
):
    """A file-mode writer that rebuilds rows from a lagging projection, after the cursor has
    passed the page: its rows would be served as proven because the page looks caught up."""
    catch_up(stored)
    index = index_of(stored)
    identity = index.identity
    index.upsert_batch(
        [(ALPHA, ["a chunk of the projection"], encoder(["a chunk of the projection"]), 1.0)],
        identity=identity,
    )

    assert index.store_stamps([ALPHA])[ALPHA].owed
    assert ALPHA not in hit_paths(stored, "a chunk of the projection")

    catch_up(stored)
    assert chunk_texts(stored, ALPHA) != ["a chunk of the projection"]
    assert ALPHA in hit_paths(stored, "lighthouse keeper tide")


def test_rows_from_before_the_first_pass_are_not_served_until_the_pass_stamps_them(stored, encoder):
    """A sidecar that a file-mode vault filled before it migrated: its rows carry no stamp, and a
    reader that serves what it cannot prove would serve them from the first query."""
    catch_up(stored)
    with closing(sqlite3.connect(index_of(stored).path)) as database, database:
        database.execute("DELETE FROM store_page_vectors")
        database.execute(
            "DELETE FROM meta WHERE key IN (?, ?)", (STORE_CURSOR_REVISION, STORE_CURSOR_SEQ)
        )
    assert index_of(stored).store_cursor() is None
    assert ALPHA not in hit_paths(stored, "lighthouse keeper tide")

    catch_up(stored)

    assert ALPHA in hit_paths(stored, "lighthouse keeper tide")


def test_a_bounded_turn_leaves_the_cursor_behind_the_pages_it_did_not_reach(stored, encoder):
    """A cursor that jumps over the pages a turn's budget cut off, so they are never embedded."""
    first = vectors.drain(stored, pages=1, publication=1)

    assert first.more and first.embedded == 1
    assert index_of(stored).store_cursor() is None

    catch_up(stored, pages=1, publication=1)
    assert index_of(stored).store_cursor() is not None


def test_the_service_turn_drains_a_store_mode_vault_without_a_receipt(stored, writer, encoder):
    """A semantic drain that waits for a receipt, which a store-mode commit never queues, so no
    vector row is ever written."""
    drain = semantic_drain.SemanticDrain(stored)

    for _ in range(50):
        progressed, _interval = drain._turn()
        if not progressed:
            break
    commit(writer, HARBOUR)
    for _ in range(50):
        progressed, _interval = drain._turn()
        if not progressed:
            break

    assert (
        index_of(stored).store_stamps([ALPHA])[ALPHA].sha256 == hashlib.sha256(HARBOUR).hexdigest()
    )


def drain_and_die(environment, publications):
    """`vectors.drain` in a fresh interpreter that the operating system kills after a publish."""
    os.environ.clear()
    os.environ.update(environment)
    patch = pytest.MonkeyPatch()
    install_encoder(patch)
    published = []
    upsert = EmbeddingIndex.upsert_batch

    def upsert_then_die(self, *arguments, **keywords):
        token = upsert(self, *arguments, **keywords)
        published.append(token)
        if len(published) == publications:
            kill_self()
        return token

    EmbeddingIndex.upsert_batch = upsert_then_die
    vectors.drain(Path(environment["EVERMATTER_VAULT_PATH"]), publication=1)
    os._exit(0)


def test_a_drain_killed_between_publications_resumes_with_the_rows_of_an_uninterrupted_one(
    stored, encoder
):
    """A restart that begins again (re-embedding what the dead drain finished) or that skips a page
    whose rows the dead drain never wrote: the rows must equal those of a drain that never died."""
    catch_up(stored)
    reference = sidecar_state(stored)
    pages = len(index_of(stored).store_stamps())
    for suffix in ("", "-wal", "-shm"):
        path = index_of(stored).path
        path.with_name(path.name + suffix).unlink(missing_ok=True)
    embeddings.clear_embedding_indexes()

    child = multiprocessing.get_context("spawn").Process(
        target=drain_and_die, args=(dict(os.environ), 2)
    )
    child.start()
    child.join(180)
    assert child.exitcode == KILLED
    done_before_the_kill = set(index_of(stored).store_stamps())
    assert len(done_before_the_kill) == 2 and len(done_before_the_kill) < pages
    assert index_of(stored).store_cursor() is None, "the census was not finished"

    encoder.texts.clear()
    resumed = catch_up(stored)

    assert resumed.embedded == pages - 2
    assert sidecar_state(stored) == reference
    reembedded_by_the_dead_drain = [
        rel
        for rel in done_before_the_kill
        if any(text in encoder.texts for text in chunk_texts(stored, rel))
    ]
    assert reembedded_by_the_dead_drain == [], "the pages that the dead drain finished were kept"


def note(title: str, text: str) -> bytes:
    return f"---\ntitle: {title}\ntype: note\n---\n# {title}\n\n{text}\n".encode()


def foreign_rows(index: EmbeddingIndex, rel: str, text: str) -> None:
    """Rows for `rel` as a writer other than the store drain leaves them: no stamp."""
    vector = Encoder()([text])
    index.upsert_batch([(rel, [text], vector, 1.0)], identity=index.identity)


def sidecar_execute(root, sql: str, *arguments) -> None:
    with closing(sqlite3.connect(index_of(root).path)) as database, database:
        database.execute(sql, arguments)


def unreadable_mode(_root):
    raise OSError("the mode record is unreadable")


def test_a_census_keeps_the_rows_of_files_the_store_does_not_own_and_drops_a_gone_pages(
    stored, encoder
):
    """A census that deletes the vectors of notes in a dot-folder or outside the Knowledge Base:
    the file-mode walk embedded them and store mode never embeds them again, so find loses them."""
    unowned = ("Knowledge Base/.drafts/Outside.md", "Elsewhere/Outside.md")
    gone = "Knowledge Base/Notes/Gone.md"
    catch_up(stored)
    index = index_of(stored)
    for rel in (*unowned, gone):
        foreign_rows(index, rel, "outside lantern text")
    sidecar_execute(
        stored, "DELETE FROM meta WHERE key IN (?, ?)", STORE_CURSOR_REVISION, STORE_CURSOR_SEQ
    )

    served = hit_paths(stored, "outside lantern text")
    assert all(rel in served for rel in unowned), "the census gate does not withhold them"
    assert gone not in served, "a page the store does not hold has no proof"

    drained = catch_up(stored)

    assert drained.purged == 1
    assert chunk_texts(stored, gone) == []
    assert all(chunk_texts(stored, rel) == ["outside lantern text"] for rel in unowned)


def test_find_reports_the_unit_lane_unavailable_when_the_store_cannot_say_what_to_trust(
    stored, encoder, monkeypatch
):
    """A store that cannot be read withholds every page, and the unit lane then answers with
    nothing: `find` must call that unproved coverage, never a proved miss."""
    catch_up(stored)
    monkeypatch.setattr(mode, "store_mode_for_reads", unreadable_mode)

    hits, profile, _scope = find._vector_unit_candidates(
        stored,
        query="lighthouse keeper",
        candidate_limit=5,
        allowed_unit_refs=None,
        allowed_parent_paths={ALPHA, BETA},
        degraded_out=[],
        failed_out=[],
        timings=None,
    )

    assert hits == []
    assert (profile["status"], profile["reason"]) == ("unavailable", "coverage_incomplete")


def test_an_unreadable_store_logs_once_until_the_state_changes(stored, encoder, caplog):
    """A warning per vector query, which fills the log for as long as the store stays unreadable."""
    catch_up(stored)
    index = index_of(stored)

    def withheld_everything_while_unreadable(queries: int) -> int:
        caplog.clear()
        with pytest.MonkeyPatch.context() as broken, caplog.at_level(logging.WARNING):
            broken.setattr(mode, "store_mode_for_reads", unreadable_mode)
            for _ in range(queries):
                assert vectors.withheld(stored, index).everything
        return sum("withheld" in record.getMessage() for record in caplog.records)

    assert withheld_everything_while_unreadable(3) == 1
    assert not vectors.withheld(stored, index), "readable again"
    assert withheld_everything_while_unreadable(2) == 1, "a new outage is logged again"


def test_a_file_mode_vault_runs_its_drain_turn_when_its_mode_record_is_unreadable(
    vault, monkeypatch
):
    """A file-mode vault whose drain turn dies with its mode probe: nothing embeds it again."""
    monkeypatch.setattr(mode, "store_mode_for_reads", unreadable_mode)

    def the_store_turn(*_arguments, **_keywords):
        raise AssertionError("a vault outside store mode took the store turn")

    monkeypatch.setattr(vectors, "drain", the_store_turn)

    assert vectors.in_store_mode(vault) is False
    semantic_drain.SemanticDrain(vault)._turn()


def test_a_store_mode_vault_with_an_unreadable_mode_record_fails_its_turn(
    stored, encoder, monkeypatch
):
    """A vault the store says is in store mode, run as a file-mode vault on a mode record it
    cannot read: the file turn would embed the lagging projection."""
    monkeypatch.setattr(mode, "store_mode_for_reads", unreadable_mode)

    with pytest.raises(OSError, match="mode record"):
        semantic_drain.SemanticDrain(stored)._turn()


def test_a_cursor_beyond_the_audit_trail_makes_the_drain_compare_every_page(stored, encoder):
    """A sidecar that another store left behind keeps a cursor that this store's audit trail never
    reaches: followed, it would show the drain no page and every row would stay unproven."""
    catch_up(stored)
    index = index_of(stored)
    cursor = index.store_cursor()
    sidecar_execute(stored, "DELETE FROM store_page_vectors WHERE file_path = ?", ALPHA)
    index.set_store_cursor(cursor[0], cursor[1] + 1000)
    assert ALPHA not in hit_paths(stored, "lighthouse keeper tide")

    drained = catch_up(stored)

    assert drained.embedded == 1
    assert ALPHA in hit_paths(stored, "lighthouse keeper tide")
    assert index.store_cursor() == cursor


def test_picture_rows_cut_with_older_picture_terms_are_withheld_then_recut_alone(
    stored, writer, encoder, monkeypatch
):
    """An upgrade that moves the picture terms: a store-mode sidecar would keep serving picture
    chunks without the new terms, because the cursor shows the drain no changed page."""
    picture = "Knowledge Base/Notes/Harbour photo.jpg.md"
    commit(
        writer,
        b'---\ntitle: "Harbour photo.jpg"\nmedia_type: image\nmedia_file: "Notes/Harbour photo.jpg"\n'
        b'imported_from: "/import/Summer trip/Day 2/Harbour photo.jpg"\nimport_collection: "Summer trip"\n'
        b'collection_path: "Day 2/Harbour photo.jpg"\n---\n# Harbour photo.jpg\n',
        picture,
    )
    catch_up(stored)
    assert any("Summer trip" in text for text in chunk_texts(stored, picture))
    monkeypatch.setattr(picture_terms, "PICTURE_TERMS_VERSION", picture_terms.PICTURE_TERMS_VERSION + 1)

    assert picture not in vectors.current_page_hashes(stored, index_of(stored), {picture, ALPHA})
    assert picture not in hit_paths(stored, "summer trip day")
    assert ALPHA in hit_paths(stored, "lighthouse keeper tide"), "pages that are not pictures stay"
    recut = catch_up(stored)
    again = catch_up(stored)

    assert recut.embedded == 1, "only the picture page is cut again"
    assert picture in hit_paths(stored, "summer trip day")
    assert set(vectors.current_page_hashes(stored, index_of(stored), {picture, ALPHA})) == {picture, ALPHA}
    assert again.embedded == 0


def test_a_page_that_keeps_failing_does_not_keep_the_pages_behind_it_owed(stored, writer, encoder):
    """A retry that takes the same four owed pages each turn: pages that fail for good, ahead of a
    page that would succeed, keep it owed (and withheld) for ever."""
    stubborn = [f"Knowledge Base/Notes/Aa{number}.md" for number in range(4)]
    fine = "Knowledge Base/Notes/Zz.md"
    catch_up(stored)
    encoder.refuse = "kettle"
    for rel in stubborn:
        commit(writer, note(rel, "stubborn kettle"), rel)
    commit(writer, note("Zz", "fine kettle"), fine)
    catch_up(stored)
    assert index_of(stored).store_stamps([fine])[fine].owed
    encoder.refuse = "stubborn"

    first = vectors.drain(stored)
    second = vectors.drain(stored)

    assert not index_of(stored).store_stamps([fine])[fine].owed
    assert (first.more, second.more) == (False, True), "more owed pages wait after a gain"


def test_a_sidecar_gets_its_stamp_table_with_its_first_stamp_and_not_before(vault, encoder):
    """A file-mode sidecar that carries stamp triggers: every row insert and delete of its rebuilds
    runs a lookup that can never match."""
    index = index_of(vault)
    identity = recall_space.current_identity(embeddings.VECTOR_DIM)
    index.upsert_batch([(ALPHA, ["a chunk"], encoder(["a chunk"]), 1.0)], identity=identity)

    with closing(sqlite3.connect(index.path)) as database:
        objects = database.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'store_page_vectors%'"
        ).fetchall()
    assert objects == []
    assert index.store_stamps() == {} and index.store_owed_paths(4) == []
    assert ALPHA in index.row_paths()
    assert index.purge_paths_if_present([ALPHA]) == 1

    index.upsert_batch([(ALPHA, ["a chunk"], encoder(["a chunk"]), 1.0)], identity=identity)
    index.record_store_stamps({ALPHA: StoreStamp("a" * 64, 7)})
    assert index.store_stamps([ALPHA])[ALPHA] == StoreStamp("a" * 64, 7)
    index.upsert_batch([(ALPHA, ["another"], encoder(["another"]), 1.0)], identity=identity)
    assert index.store_stamps([ALPHA])[ALPHA].owed, "the stamp table now watches the rows"


def test_the_store_drain_embeds_the_pages_that_the_file_mode_walk_embeds(vault):
    """A path rule that drifts from the walk: store mode would embed pages that search never
    reaches, or leave out pages that it does."""
    names = [
        "Notes/Plain.md",
        "Notes/Deep/Deeper/Plain.md",
        ".drafts/Hidden.md",
        "_trash/Gone.md",
        "_archive/Old.md",
        "_attachments/Note.md",
        "_Governance/Policy.md",
        ".exomem-batch-1/Part.md",
        "Notes/Plain.sync-conflict-20260101-ab.md",
        "Notes/index.md",
        "Notes/readme.txt",
    ]
    knowledge_base = vault / "Knowledge Base"
    for name in names:
        (knowledge_base / name).parent.mkdir(parents=True, exist_ok=True)
        (knowledge_base / name).write_text("---\ntitle: T\n---\n# T\n\nA page.\n")
    # The walk's callers apply `is_embeddable_path` to what it yields, as the file-mode drain does.
    walked = {
        Path(path).relative_to(vault).as_posix()
        for path in index_paths.iter_index_markdown(vault)
        if index_paths.is_embeddable_path(Path(path))
    }

    disagreements = {
        name: (f"Knowledge Base/{name}" in walked, vectors.embeddable(f"Knowledge Base/{name}"))
        for name in names
        if (f"Knowledge Base/{name}" in walked) != vectors.embeddable(f"Knowledge Base/{name}")
    }

    assert disagreements == {}


@pytest.mark.parametrize("gap", ["the store cannot be read", "the only page waits for its vectors"])
def test_find_reports_the_chunk_lane_degraded_when_the_store_cannot_say_what_to_trust(
    stored, writer, encoder, monkeypatch, gap
):
    """A store that cannot be read withholds every page's vectors, and one that was just written withholds
    those of the new page. The chunk lane then answers with nothing: `find` must not report that as the lane
    searching and finding no match."""
    catch_up(stored)
    recall = {ALPHA, BETA}

    def lane(degraded: list[str]):
        return find_candidates.collect_candidates(
            stored, query="lighthouse keeper", query_norm="lighthouse keeper", limit=10,
            scope="kb", mode="vector", graph=False, temporal=False, intent="conceptual",
            prefer_compiled=False, prefer_active=False, prefer_used=False,
            config=DEFAULT_RANKING, timings=None, snapshot=find.FreshnessSnapshot(stored),
            page_of=lambda _path: None,
            keyword_match_paths=lambda *_a, **_k: [],
            outbound_wikilink_paths=lambda *_a, **_k: [],
            get_query_resolver=lambda *_a, **_k: None, record_degradation=lambda _lane: None,
            degraded_out=degraded, failed_out=[], recall_paths=recall, capture_trace=True,
        )

    readable = lane([])
    assert readable.lane_statuses["vector"]["status"] == "participated"

    if gap == "the store cannot be read":
        monkeypatch.setattr(vectors, "in_store_mode", unreadable_mode)
    else:
        commit(writer, HARBOUR)
        recall = {ALPHA}
    degraded: list[str] = []
    unproved = lane(degraded)

    assert unproved.vector_ranking == []
    assert unproved.lane_statuses["vector"]["status"] == "unavailable"
    assert unproved.lane_statuses["vector"]["reason"] == "coverage_incomplete"
    assert degraded == ["embeddings"]


def go_cold(root) -> None:
    """The caches a freshly started process lacks: parsed pages, catalogue handles and the resident vector matrix."""
    find.clear_cache()
    freshness.clear()
    lexstore.clear_stores()
    embeddings.clear_embedding_indexes()


def vector_answers(root, lane: str, *, settle: bool) -> tuple:
    """What `find` answers on one lane: each hit's path, vector rank and score, and what it reports degraded.

    A managed process answers a cold matrix with a degraded lane and loads it behind the request, so
    ``settle`` asks again until the lane is whole.
    """
    for _ in range(400):
        degraded: list[str] = []
        found = find.find(
            root, query="lighthouse keeper tide", limit=15, mode=lane, graph=False, rerank=False,
            degraded_out=degraded,
        )
        if not settle or not degraded:
            break
        time.sleep(0.05)
    return (
        [(hit.path, hit.vector_rank, round(hit.vector_score or 0.0, 5)) for hit in found],
        degraded,
    )


def serve_managed(root) -> None:
    """A managed service's request admission once its required warm finished, with the vector matrix still cold."""
    readiness.manage_runtime()  # the `encoder` fixture's teardown resets it
    readiness.begin_warm()
    try:
        warmup.warm_retrieval_catalog(root)
    finally:
        readiness.finish_warm()


@pytest.mark.parametrize("managed", [False, True], ids=["one-shot", "managed-service"])
def test_a_store_mode_vector_and_hybrid_find_return_file_modes_hits_cold_and_warm(
    vault, encoder, monkeypatch, managed
):
    """A store-mode find that serves no vector hits, or other ones than file mode on the same pages,
    cold (where a managed service defers the matrix load) or warm."""
    if managed:
        monkeypatch.setenv("EVERMATTER_EAGER_BOOT", "1")
        monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", "auto")

    def lanes() -> dict:
        answers = {}
        for stage in ("cold", "warm"):
            if stage == "cold":
                go_cold(vault)
                if managed:
                    serve_managed(vault)
            for lane in ("vector", "hybrid"):
                answers[stage, lane] = vector_answers(vault, lane, settle=stage == "warm")
        return answers

    assert index_of(vault).rebuild_all() > 0
    if managed:
        lexstore.ensure_fresh(vault)
        memory_refs.ReferenceIndex(vault).rebuild_all()  # a managed recall never builds it on its own thread
    in_files = lanes()
    expected = {lane: in_files["warm", lane][0] for lane in ("vector", "hybrid")}
    assert expected["vector"], "file mode answers the vector lane"
    assert not in_files["warm", "vector"][1], "and reports it whole once warm"

    assert migration.migrate_apply(vault) == 0
    catch_up(vault)
    # Only the store holds the pages now: a vector read of a projection answers differently.
    for rel in (ALPHA, BETA):
        (vault / rel).write_text(POISON)
    in_the_store = lanes()

    for (stage, lane), (hits, degraded) in in_the_store.items():
        # A managed service may answer a cold matrix as a degraded lane while it loads, never with other hits.
        may_be_degraded = managed and stage == "cold"
        assert may_be_degraded or not degraded, f"{stage} {lane} is whole"
        assert degraded or hits == expected[lane], f"{stage} {lane} hits are file mode's"


def wait_until(condition, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        time.sleep(0.05)


def test_a_committed_write_wakes_the_idle_drain_instead_of_waiting_for_its_poll(
    served, encoder, monkeypatch
):
    """A write whose vectors wait out the drain's idle poll: until then the vector lane leaves the
    page out. The poll is far longer than this test, so only a wake can bring the drain in."""
    monkeypatch.setattr(semantic_drain, "IDLE_POLL_SECONDS", 600.0)
    turns = []
    drain_once = vectors.drain

    def counted(*arguments, **keywords):
        turns.append(drain_once(*arguments, **keywords))
        return turns[-1]

    monkeypatch.setattr(vectors, "drain", counted)
    drain = semantic_drain.SemanticDrain(served).start()
    try:
        wait_until(lambda: turns and not turns[-1].more)  # the first pass is done: it sleeps now
        # No fan-out, so the wake is the commit's own and not a receipt's.
        vault_module.batch_atomic_write(
            [write_path.planned(served, ALPHA, HARBOUR.decode())],
            vault_root=served,
            post_commit_fanout=False,
        )
        wait_until(
            lambda: (stamp := index_of(served).store_stamps([ALPHA]).get(ALPHA)) is not None
            and stamp.sha256 == hashlib.sha256(HARBOUR).hexdigest()
        )
    finally:
        drain.stop()


def test_an_idle_drain_turn_leaves_the_model_unloaded(stored, encoder, monkeypatch):
    """A drain that loads the encoder before it knows there is work: every idle poll reloads the model
    that the reaper unloaded, so the model never leaves memory."""
    catch_up(stored)

    def load():
        raise AssertionError("an idle drain turn loaded the model")

    monkeypatch.setattr(embeddings, "backend_unavailable", load)
    drained = vectors.drain(stored)

    assert drained.blocked is None and not drained.progressed and not drained.more


def test_a_drain_turn_waits_while_a_request_is_in_flight(stored, writer, encoder):
    """A drain that encodes beside a foreground request: under the GIL every stage of that request
    runs several times slower."""
    catch_up(stored)
    commit(writer, HARBOUR)
    current = hashlib.sha256(HARBOUR).hexdigest()

    def stamped() -> bool:
        stamp = index_of(stored).store_stamps([ALPHA]).get(ALPHA)
        return stamp is not None and stamp.sha256 == current

    with foreground_priority.foreground():
        worker = threading.Thread(target=vectors.drain, args=(stored,))
        worker.start()
        time.sleep(0.5)  # well inside the bulk pass's first grace wait
        assert not stamped()
    worker.join(timeout=20)
    assert stamped()


def test_a_workstation_service_keeps_a_store_mode_vaults_vectors_level_with_the_store(served, encoder, monkeypatch):
    """A workstation service that starts no vector catch-up for a store-mode vault: no page is ever
    stamped, so the vector lane withholds every store page and each read compares them all again."""
    assert not semantic_drain.mode.service_profile_enabled()
    monkeypatch.setattr(semantic_drain, "IDLE_POLL_SECONDS", 600.0)
    drain = semantic_drain.start(served)
    assert drain is not None
    try:
        wait_until(lambda: index_of(served).store_cursor() is not None)
        assert not vectors.withheld(served, index_of(served)).paths
        vault_module.batch_atomic_write(
            [write_path.planned(served, ALPHA, HARBOUR.decode())],
            vault_root=served,
            post_commit_fanout=False,
        )
        wait_until(
            lambda: (stamp := index_of(served).store_stamps([ALPHA]).get(ALPHA)) is not None
            and stamp.sha256 == hashlib.sha256(HARBOUR).hexdigest()
        )
    finally:
        drain.stop()


STATEMENTS = (
    b"---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\n"
    b"- [decision] The harbour gate closes at dusk ^gate\n- [fact] The buoy is green ^buoy\n"
)


def statement_hits(root) -> int:
    query = Encoder()(["harbour gate closes at dusk"], is_query=True)[0]
    return len(index_of(root).search_semantic_units(query, 5))


def coverage_versions(root) -> dict[str, int]:
    """The parser version that each page's statement rows were last cut with."""
    with closing(sqlite3.connect(index_of(root).path)) as database:
        rows = database.execute(
            "SELECT key, json_extract(value, '$.parser_version') FROM meta WHERE substr(key, 1, ?) = ?",
            (len(COVERAGE_PREFIX), COVERAGE_PREFIX),
        ).fetchall()
        units = database.execute("SELECT DISTINCT parent_path, parser_version FROM semantic_unit_vectors").fetchall()
    found = {key.removeprefix(COVERAGE_PREFIX): version for key, version in rows}
    assert all(found[path] == version for path, version in units)
    return found


def restart_process() -> None:
    """A new process knows only what the files hold: its first use opens the sidecar again."""
    embeddings.clear_embedding_indexes()


def raise_parser_version(root, writer_, monkeypatch) -> int:
    """What a release with a newer parser does: the store derives its pages again, the sidecar waits."""
    restart_process()
    version = semantic_index.PARSER_VERSION + 1
    monkeypatch.setattr(semantic_index, "PARSER_VERSION", version)
    for _ in range(300):
        if rederive.settle(root, writer_) == rederive.IDLE:
            return version
    raise AssertionError("the store never settled")


def watch_pages(monkeypatch, on_page=lambda _rel: None) -> list[str]:
    """Each page whose rows the drain prepares, in order; `on_page` runs before each and may raise."""
    real = embeddings.parent_rows_from_source
    tried: list[str] = []

    def prepare(root, index, rel, body, **kwargs):
        tried.append(rel)
        on_page(rel)
        return real(root, index, rel, body, **kwargs)

    monkeypatch.setattr(embeddings, "parent_rows_from_source", prepare)
    return tried


def test_a_newer_parser_renews_every_pages_statements_without_a_save_or_an_encode(
    stored, writer, encoder, monkeypatch
):
    """After a release with a newer parser, statement search skips every page until its next save."""
    commit(writer, STATEMENTS)
    catch_up(stored)
    assert statement_hits(stored) == 2
    version = raise_parser_version(stored, writer, monkeypatch)
    assert statement_hits(stored) == 0, "the case needs the fault"
    encoded, text_hits = len(encoder.texts), hit_paths(stored, "harbour gate")
    pages = len(coverage_versions(stored))
    assert ALPHA in text_hits and pages > 2

    for _ in range(pages + 1):
        drained = vectors.drain(stored, pages=1)
        assert hit_paths(stored, "harbour gate") == text_hits, "a page lost its text hits during the walk"
        if not drained.more:
            break

    assert set(coverage_versions(stored).values()) == {version}
    assert encoder.texts[encoded:] == []
    assert statement_hits(stored) == 2


def chunk_state(root) -> tuple:
    """What a reader of the chunk vectors follows: the rows, their log and their generation."""
    with closing(sqlite3.connect(index_of(root).path)) as database:
        return (
            database.execute("SELECT rowid, * FROM chunks ORDER BY rowid").fetchall(),
            database.execute("SELECT * FROM chunk_path_log ORDER BY file_path").fetchall(),
            EmbeddingIndex.cache_token(root),
        )


def test_the_renewal_leaves_the_chunk_rows_and_their_generation_alone(stored, writer, encoder, monkeypatch):
    """Each step of the walk moves the chunk generation: every reader of the chunk vectors catches up
    for nothing. A page whose chunks exceed the reuse limit is also encoded again for them."""
    from evermatter import runtime_resources

    commit(writer, STATEMENTS)
    catch_up(stored)
    version = raise_parser_version(stored, writer, monkeypatch)
    before, units, encoded = chunk_state(stored), EmbeddingIndex.unit_cache_token(stored), len(encoder.texts)
    with closing(sqlite3.connect(index_of(stored).path)) as database:
        limit = database.execute(
            "SELECT SUM(2 * length(vector) + 4 * length(CAST(content AS BLOB)) + 512) "
            "FROM semantic_unit_vectors WHERE parent_path = ?", (ALPHA,),
        ).fetchone()[0]
    # Room for the statements of the page, and not for its chunks beside them.
    prepared = runtime_resources.SemanticPreparation.__init__

    def small(self, *args, **kwargs):
        prepared(self, *args, **kwargs)
        self.reuse_allowance = limit

    monkeypatch.setattr(runtime_resources.SemanticPreparation, "__init__", small)
    catch_up(stored)

    assert set(coverage_versions(stored).values()) == {version}
    assert chunk_state(stored) == before
    assert EmbeddingIndex.unit_cache_token(stored) != units, "a cached search must not outlive the renewal"
    assert encoder.texts[encoded:] == []
    assert statement_hits(stored) == 2


def test_a_renewal_does_not_vouch_for_chunk_rows_that_changed_since_it_was_planned(
    stored, writer, encoder, monkeypatch
):
    """Another writer replaces a page's chunk rows while its statements are prepared: the renewal's
    stamp then says that rows it never saw match the page, and search serves them."""
    commit(writer, STATEMENTS)
    catch_up(stored)
    version = raise_parser_version(stored, writer, monkeypatch)

    def replace_chunks(rel):
        if rel == ALPHA and tried.count(ALPHA) == 1:
            sidecar_execute(stored, "DELETE FROM chunks WHERE file_path = ?", ALPHA)

    tried = watch_pages(monkeypatch, replace_chunks)
    while not tried.count(ALPHA):
        vectors.drain(stored, pages=1)
    assert index_of(stored).store_stamps([ALPHA])[ALPHA].owed
    catch_up(stored)

    assert ALPHA in hit_paths(stored, "harbour gate")
    assert set(coverage_versions(stored).values()) == {version}


def test_a_restart_during_the_renewal_tries_failed_pages_again_and_repeats_no_renewed_page(
    stored, writer, encoder, monkeypatch
):
    """A restart that renews pages again, or that forgets a page whose renewal failed before it."""
    catch_up(stored)
    raise_parser_version(stored, writer, monkeypatch)
    pages = sorted(coverage_versions(stored))
    broken = {pages[0]}

    def refuse_broken(rel):
        if rel in broken:
            raise RuntimeError("this page fails")

    tried = watch_pages(monkeypatch, refuse_broken)
    assert vectors.drain(stored, pages=2).more
    assert tried == pages[:2]

    broken.clear()
    restart_process()
    catch_up(stored)

    assert tried == [*pages[:2], pages[0], *pages[2:]]


def test_a_save_during_the_renewal_is_embedded_before_the_next_page_of_the_walk(
    stored, writer, encoder, monkeypatch
):
    """A save that waits until a whole batch of old pages is renewed: search leaves the page out until then."""
    saved = "Knowledge Base/Notes/Zz.md"
    catch_up(stored)
    version = raise_parser_version(stored, writer, monkeypatch)
    pages = sorted(coverage_versions(stored))

    def save_once(_rel):
        if len(tried) == 1:
            commit(writer, note("Zz", "A new buoy was moored."), saved)

    tried = watch_pages(monkeypatch, save_once)
    first = vectors.drain(stored)
    assert (tried, first.more) == (pages[:1], True)

    catch_up(stored)
    assert tried == [pages[0], saved, *pages[1:]]
    assert set(coverage_versions(stored).values()) == {version}


@pytest.mark.parametrize("fails", ["prepare", "publish"])
def test_a_page_whose_renewal_fails_keeps_its_text_hits_and_is_tried_again_after_each_rest(
    stored, writer, encoder, monkeypatch, fails
):
    """A failed renewal that withholds a page whose rows still match its bytes, that stops the pages
    behind it, or that every idle poll repeats."""
    now = [1_000_000.0]
    monkeypatch.setattr(vectors, "time", SimpleNamespace(monotonic=lambda: now[0]))
    commit(writer, STATEMENTS)
    catch_up(stored)
    version = raise_parser_version(stored, writer, monkeypatch)
    text_hits = hit_paths(stored, "harbour gate")
    publish = EmbeddingIndex.upsert_batch
    broken = {ALPHA}

    def refuse(rel):
        if rel in broken and fails == "prepare":
            raise RuntimeError("this page fails")

    def refuse_publication(self, replacements, *args, **kwargs):
        if fails == "publish" and broken & kwargs["store_stamps"].keys():
            raise RuntimeError("this page fails")
        return publish(self, replacements, *args, **kwargs)

    tried = watch_pages(monkeypatch, refuse)
    monkeypatch.setattr(EmbeddingIndex, "upsert_batch", refuse_publication)

    catch_up(stored, publication=1)
    behind = [path for path, held in coverage_versions(stored).items() if held != version]
    assert behind == [ALPHA], "the other pages are renewed"
    assert not index_of(stored).store_stamps([ALPHA])[ALPHA].owed
    assert ALPHA in text_hits and hit_paths(stored, "harbour gate") == text_hits
    for _ in range(3):
        catch_up(stored, publication=1)
    assert tried.count(ALPHA) == 1, "an idle poll repeats the failure"

    for tries in (2, 3):
        now[0] += vectors.RENEWAL_REST_SECONDS + 1
        for _ in range(3):
            catch_up(stored, publication=1)
        assert tried.count(ALPHA) == tries
    broken.clear()
    now[0] += vectors.RENEWAL_REST_SECONDS + 1
    catch_up(stored, publication=1)

    assert set(coverage_versions(stored).values()) == {version} and statement_hits(stored) == 2
    assert len(tried) == len(set(tried)) + 3, "a later walk takes only the page that was left"


def test_a_page_that_keeps_failing_neither_holds_back_the_renewal_nor_costs_each_of_its_turns(
    stored, writer, encoder, monkeypatch
):
    """One page that the encoder refuses for good: no other page gets its statements back, or each turn
    of a walk of hours pays a full attempt on it."""
    now = [1_000_000.0]
    monkeypatch.setattr(vectors, "time", SimpleNamespace(monotonic=lambda: now[0]))
    for number in range(8):
        path = f"Knowledge Base/Notes/Many{number}.md"
        commit(writer, note(path, f"buoy {number}"), path)
    catch_up(stored)
    encoder.refuse = "kettle"
    commit(writer, note("Beta", "stubborn kettle"), BETA)
    catch_up(stored)
    assert index_of(stored).store_stamps([BETA])[BETA].owed
    version = raise_parser_version(stored, writer, monkeypatch)
    tried = watch_pages(monkeypatch)

    for _ in range(3):
        assert vectors.drain(stored, pages=2).more
    assert tried.count(BETA) == 1
    now[0] += semantic_drain.IDLE_POLL_SECONDS
    assert vectors.drain(stored, pages=2).more
    assert tried.count(BETA) == 2, "it is still tried at the pace of the idle poll"
    catch_up(stored)

    assert {path for path, held in coverage_versions(stored).items() if held != version} == {BETA}


@pytest.mark.parametrize("wrote", ["a save", "an owed page's retry", "a full rebuild"])
def test_pages_that_an_earlier_release_cut_after_a_rollback_are_renewed_by_the_next_update(
    stored, writer, encoder, monkeypatch, wrote
):
    """A finished walk that a rollback leaves behind: the pages cut meanwhile stay out of statement
    search. The retry and the rebuild do not move the cursor, so the sidecar has no trace of them."""
    earlier = semantic_index.PARSER_VERSION
    commit(writer, STATEMENTS)
    catch_up(stored)
    version = raise_parser_version(stored, writer, monkeypatch)
    catch_up(stored)
    if wrote == "an owed page's retry":
        encoder.refuse = "One more line"
        commit(writer, STATEMENTS + b"\nOne more line.\n")
        assert catch_up(stored).owed == 1
        encoder.refuse = None
    elif wrote == "a save":
        commit(writer, STATEMENTS + b"\nOne more line.\n")
    cursor = index_of(stored).store_cursor()

    restart_process()
    with monkeypatch.context() as rolled_back:
        rolled_back.setattr(semantic_index, "PARSER_VERSION", earlier)
        rolled_back.setattr(vectors, "_walk_due", lambda _index: None)  # it has no walk
        if wrote == "a full rebuild":
            index_of(stored).rebuild_all()
        assert catch_up(stored).embedded
    assert coverage_versions(stored)[ALPHA] == earlier
    assert (index_of(stored).store_cursor() == cursor) == (wrote != "a save")
    encoded = len(encoder.texts)

    restart_process()
    assert statement_hits(stored) == 0
    catch_up(stored)

    # A full rebuild also writes rows for files that are not the store's pages. The drain leaves those.
    held = {path: held for path, held in coverage_versions(stored).items() if vectors.owned(path)}
    assert held and set(held.values()) == {version}
    assert encoder.texts[encoded:] == []
    assert statement_hits(stored) == 2


def test_a_drain_can_finish_the_walk_while_another_checks_for_owed_pages(stored, writer, encoder, monkeypatch):
    commit(writer, HARBOUR)
    catch_up(stored)
    restart_process()
    index = index_of(stored)
    owed = StoreRecord.owed_paths
    finished = False

    def finish_walk(record, limit):
        nonlocal finished
        paths = owed(record, limit)
        walk = vectors._walk_due(index)
        assert walk is not None
        vectors._advance_walk(walk, None, False)
        finished = True
        return paths

    monkeypatch.setattr(StoreRecord, "owed_paths", finish_walk)
    drained = vectors.drain(stored)
    assert finished
    assert not drained.more and not drained.blocked
    assert not drained.progressed


def test_after_the_renewal_neither_an_idle_poll_nor_a_save_reads_the_coverage_records(
    stored, writer, encoder, monkeypatch
):
    """A poll, or each save, that reads every page's coverage record although no parser changed."""
    catch_up(stored)
    raise_parser_version(stored, writer, monkeypatch)
    scans = []
    scan = StoreRecord.outdated_pages

    def counted(*arguments):
        scans.append(arguments)
        return scan(*arguments)

    monkeypatch.setattr(StoreRecord, "outdated_pages", counted)
    catch_up(stored)
    assert scans, "the walk reads them"
    scans.clear()

    vectors.drain(stored)
    for body in (HARBOUR, STATEMENTS):
        commit(writer, body)
        assert catch_up(stored).embedded == 1

    assert scans == []


def test_a_statement_search_after_a_long_renewal_does_not_load_the_matrix_again(
    stored, writer, encoder, monkeypatch
):
    """A search during or after a walk over more pages than a search may catch up: each one loads every
    statement vector again, for as long as the walk lasts."""
    for number in range(embedding_index.UNIT_CATCHUP_MAX_PATHS):
        body = f"---\ntitle: Many {number}\ntype: note\n---\n# Many\n\n- [fact] Buoy {number} is green ^b\n"
        commit(writer, body.encode(), f"Knowledge Base/Notes/Many{number:02}.md")
    commit(writer, STATEMENTS)
    catch_up(stored)
    version = raise_parser_version(stored, writer, monkeypatch)
    statement_hits(stored)  # the matrix is resident now
    loads = []
    load = EmbeddingIndex._load_unit_rows

    def counted(*arguments):
        loads.append(threading.current_thread().name)
        return load(*arguments)

    monkeypatch.setattr(EmbeddingIndex, "_load_unit_rows", counted)
    renewed = catch_up(stored)
    assert renewed.embedded > embedding_index.UNIT_CATCHUP_MAX_PATHS
    query = Encoder()(["harbour gate closes at dusk"], is_query=True)[0]

    found = index_of(stored).search_semantic_units(query, 10)

    assert loads == []
    assert set(coverage_versions(stored).values()) == {version}
    restart_process()
    assert found and found == index_of(stored).search_semantic_units(query, 10), "a cold load finds the same"

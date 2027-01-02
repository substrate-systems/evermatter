"""A store-mode vault's vectors: computed after commit from the store's bytes, stamped, and gated.

OpenSpec make-vault-store-canonical, task 6.1. The vault is the migration suite's generated
vault, moved into store mode by ``store-mode migrate``; the writer is a real store writer on the
migrated store. The encoder is a deterministic hash of the words of a text, so nothing downloads a
model. The drain runs here by direct calls, as the semantic drain's turn calls it. The interpreter
that dies in the resume case is a real child process, killed by the operating system.
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import multiprocessing
import os
import sqlite3
import subprocess
import sys
import threading
import time
import tracemalloc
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
from test_collection_store_migration import stop_writer
from test_managed_collections_migration import coordinator_url, loopback_coordinator  # noqa: F401
from test_vault_store_migration import ALPHA, BETA

from evermatter import (
    compiled_history,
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
    STORE_CURSOR_REVISION,
    STORE_CURSOR_SEQ,
    EmbeddingIndex,
    StoreRecord,
    StoreStamp,
)
from evermatter.governance.principal import library_scope
from evermatter.ranking_config import DEFAULT_RANKING
from evermatter.vault_store import mode, read, rederive, vector_coverage, vectors, write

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


def vector_paths(root):
    """The acceptance run's reading of the sidecar, made by its own child program."""
    from test_store_mode_rehearsal_preflight import rehearsal

    done = subprocess.run(
        [sys.executable, "-c", rehearsal._VECTOR_PATHS_CHILD, str(root)],
        capture_output=True, text=True, check=True, timeout=60,
    )
    return json.loads(done.stdout)


def test_the_acceptance_start_embeds_the_files_outside_the_store_and_adds_no_sidecar(
    stored, encoder, monkeypatch, tmp_path
):
    """The preparation of the read pairs: the drain alone leaves these files out, so the file mode
    would search more vectors than the store mode."""
    from test_store_mode_rehearsal_preflight import rehearsal

    from evermatter import __main__ as entry

    monkeypatch.setattr(recall_migration, "_embedding_skip_reason", lambda: None)
    monkeypatch.setattr(
        recall_migration, "_target_identity", lambda: recall_space.current_identity(embeddings.VECTOR_DIM)
    )
    draft = stored / rehearsal.DOT_NOTE
    draft.parent.mkdir()
    draft.write_text("---\ntitle: Draft\n---\n# Draft\n\nA lantern in a dot-folder.\n", encoding="utf-8")
    catch_up(stored)
    before = vector_paths(stored)
    answer = tmp_path / "job.json"
    # Set to itself, so that the teardown puts the job back after the start's program has replaced it.
    monkeypatch.setattr(recall_migration, "run", recall_migration.run)
    monkeypatch.setattr(entry, "main", lambda: recall_migration.run(stored, threading.Event()) != "current")
    monkeypatch.setattr(sys, "argv", ["-c", str(answer)])

    with pytest.raises(SystemExit) as left:
        exec(rehearsal._SERVE_KEEPING_THE_JOB, {})

    after = vector_paths(stored)
    assert not left.value.code and json.loads(answer.read_text())["ended"] == "current"
    encoded = rehearsal.encoded_by_job(before, after)
    assert rehearsal.DOT_NOTE in encoded and any(rel.endswith("/_collection.md") for rel in encoded)
    assert not any(vectors.owned(rel) for rel in encoded)
    assert set(encoded) == set(after["outside"]) - set(before["outside"])
    assert after["sidecars"] == before["sidecars"] == [index_paths.EMBEDDINGS_SIDECAR]
    assert set(before["chunks"]) == set(after["chunks"]) - set(encoded), "the drain's rows stand"


def test_a_generated_trial_vault_holds_a_collection_manifest_and_a_note_in_a_dot_folder(tmp_path):
    """A trial on a generated vault must cover the files that only the recall job embeds."""
    from test_store_mode_rehearsal_preflight import SCRIPT, rehearsal

    if sys.platform != "linux":
        pytest.skip("the driver runs on Linux only: it reads /proc")
    generated, never = tmp_path / "vault", tmp_path / "live"
    never.mkdir()

    def drive(command, *extra):
        done = subprocess.run(
            [
                sys.executable, str(SCRIPT), command, "--vault", str(generated), "--never", str(never),
                "--scratch", str(tmp_path / f"{command}-scratch"), "--out", str(tmp_path / f"{command}-out"), *extra,
            ],
            capture_output=True, text=True, timeout=90,
        )
        assert done.returncode == 0, done.stdout[-600:] + done.stderr[-1500:]

    drive("synth", "--pages", str(rehearsal.MIN_PAGES))
    drive("prepare", "--stage-to", str(tmp_path / "stage"))

    walked = {path.relative_to(generated).as_posix() for path in index_paths.iter_index_markdown(generated)}
    outside = {rel for rel in walked if not vectors.owned(rel)}
    assert rehearsal.DOT_NOTE in outside and any(rel.endswith("/_collection.md") for rel in outside)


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


#: More lines than the budget holds a window with its vector for, at the legacy width that these tests use and at
#: wider ones, and few enough to be read and cut inside it.
LONG_TRANSCRIPT = 6_000
#: More lines than the budget holds even without a vector for each.
ENDLESS_TRANSCRIPT = 30_000
#: The counts that earlier builds parked a page with: written out, so that a count which did not go up is noticed.
OLDER_COUNTS = (1 << 30, (1 << 30) + 1)


def attempts_of(root, rel: str) -> int:
    with closing(sqlite3.connect(index_of(root).path)) as database:
        return database.execute(
            "SELECT attempts FROM store_page_vectors WHERE file_path = ?", (rel,)
        ).fetchone()[0]


def park_as_an_older_build(root, writer_, body: bytes, rel: str = ALPHA, count: int = OLDER_COUNTS[0]) -> None:
    """A page with these bytes, given up on by the earlier build that parked with `count`."""
    with pytest.MonkeyPatch.context() as older:

        def refuse(*_arguments, **_keywords):
            raise runtime_resources.PreparationBudgetExceeded("semantic preparation budget exceeded")

        older.setattr(embeddings, "parent_rows_from_source", refuse)
        commit(writer_, body, rel)
        assert catch_up(root).owed == 1
    sidecar_execute(root, "UPDATE store_page_vectors SET attempts = ? WHERE file_path = ?", count, rel)


def encode_in_turns(monkeypatch, encoder, on_batch) -> None:
    """The encoder behind the real turns of a bulk encode, which is where a stop is seen; `on_batch` runs in each."""

    def encode(texts, **_options):
        on_batch(texts)
        return encoder(texts)

    model = SimpleNamespace(device="cpu", encode=encode)

    def embed(texts, *, is_query=False):
        return embeddings._encode_in_turns(
            model, texts, admission=runtime_resources.model_admission, execution=runtime_resources.model_execution
        )

    monkeypatch.setattr(embeddings, "embed_texts", embed)


def test_an_edit_of_a_page_with_many_statements_encodes_only_what_changed(stored, writer, encoder, monkeypatch):
    """Defect: past 4 MiB of stored rows no vector was reused, so each edit of a long page, and a move into the
    store, ran all of its text through the model again."""
    def page(facts):
        lines = "\n".join(f"- [fact] The harbour log names vessel {number} at berth {number % 7}." for number in facts)
        return f"---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\n## Observations\n\n{lines}\n".encode()

    commit(writer, page(range(1200)))
    assert catch_up(stored).owed == 0
    with closing(sqlite3.connect(index_of(stored).path)) as sidecar:
        size = sidecar.execute(
            "SELECT SUM(2 * length(vector) + 512) FROM semantic_unit_vectors WHERE parent_path = ?", (ALPHA,)
        ).fetchone()[0]
    assert size > 4 * 1024 * 1024, "the page is past the old limit"
    encoder.texts.clear()

    commit(writer, page([*range(1200), 9999]))
    assert catch_up(stored).owed == 0

    assert encoder.texts and len(encoder.texts) <= 3, "the new statement and the last chunk"
    assert ALPHA in hit_paths(stored, "harbour log vessel 9999")

    # A short page that replaces it must not bring all of the old vectors into memory.
    held = []
    read = EmbeddingIndex.stored_text_vectors
    monkeypatch.setattr(
        EmbeddingIndex, "stored_text_vectors",
        lambda *args, **kwargs: held.append(read(*args, **kwargs)) or held[-1],
    )
    commit(writer, page([3]))
    assert catch_up(stored).owed == 0
    assert held and max(len(chunks) + len(units) for chunks, units in held) <= 3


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


@pytest.mark.parametrize("lines", [LONG_TRANSCRIPT, 100], ids=["batched", "whole"])
def test_a_save_is_found_by_meaning_before_the_topics_of_a_transcript_are_scored(
    stored, writer, encoder, monkeypatch, lines
):
    """A note prepared first and published with the pages after it stays out of the search by meaning
    for the minutes that the recording behind it takes."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    commit(writer, timed_transcript(lines), "Knowledge Base/Notes/Watch 1.md")
    commit(writer, HARBOUR)
    current = []

    def at_topics(texts, *, is_query=False):
        if any("reads mark" in text and "[" not in text for text in texts):  # only the chunks carry timestamps
            current.append(index_of(stored).store_stamps([ALPHA])[ALPHA].sha256 == stored_sha(stored, ALPHA))
        return encoder(texts, is_query=is_query)

    monkeypatch.setattr(embeddings, "embed_texts", at_topics)

    assert vectors.drain(stored).embedded == 2
    assert current and all(current)


def test_a_page_whose_publication_fails_before_a_transcript_is_not_passed_over(stored, writer, encoder, monkeypatch):
    """A sidecar that is busy for a moment fails the rows and their debt; if the turn then moved its cursor on,
    nothing would embed the note again until its next save."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    commit(writer, timed_transcript(100), "Knowledge Base/Notes/Watch 1.md")
    commit(writer, HARBOUR)
    failed = []

    def busy_once(name):
        real = getattr(EmbeddingIndex, name)

        def call(self, *arguments, **keywords):
            if name not in failed:
                failed.append(name)
                raise sqlite3.OperationalError("database is locked")
            return real(self, *arguments, **keywords)

        monkeypatch.setattr(EmbeddingIndex, name, call)

    busy_once("upsert_batch")
    busy_once("record_store_stamps")
    catch_up(stored)

    assert failed == ["upsert_batch", "record_store_stamps"]
    stamp = index_of(stored).store_stamps([ALPHA])[ALPHA]
    assert (stamp.owed, stamp.sha256) == (False, stored_sha(stored, ALPHA))


@pytest.mark.parametrize("lines", [LONG_TRANSCRIPT, 100], ids=["batched", "whole"])
def test_a_stop_after_a_transcript_keeps_the_pages_that_the_turn_finished(
    stored, writer, encoder, monkeypatch, lines
):
    """A restart during a page that throws away the minutes spent on the recordings before it."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    speakers = {
        f"Knowledge Base/Notes/Watch {number}.md": who for number, who in enumerate(("bosun", "cook", "mate", "nurse"))
    }
    *finished, stopped = speakers
    for rel in finished:
        body = timed_transcript(lines).replace(b"pilot", speakers[rel].encode())
        park_as_an_older_build(stored, writer, body, rel)
    log_book = "\n\n".join(f"the nurse reads mark {number} " + "aloud " * 300 for number in range(100))
    park_as_an_older_build(stored, writer, note("Watch", log_book), stopped)
    stop = threading.Event()
    before_the_stop = []

    def stop_halfway(texts):
        if not stop.is_set() and any("nurse" in text for text in texts):
            before_the_stop.extend(published)
            stop.set()

    encode_in_turns(monkeypatch, encoder, stop_halfway)
    if lines == LONG_TRANSCRIPT:
        # Small rows, so that only the scoring in batches publishes each page at once.
        monkeypatch.setattr(vectors, "_rows_bytes", lambda _rows: 4096)
    published = []
    upsert = EmbeddingIndex.upsert_batch

    def watched(self, *arguments, **keywords):
        published.append(sorted(keywords["store_stamps"]))
        return upsert(self, *arguments, **keywords)

    monkeypatch.setattr(EmbeddingIndex, "upsert_batch", watched)

    with pytest.raises(foreground_priority.BulkCancelled):
        vectors.drain(stored, stop=stop)

    stamps = index_of(stored).store_stamps(speakers)
    assert [rel for rel in speakers if stamps[rel].owed] == [stopped]
    assert all(chunk_texts(stored, rel) for rel in finished)
    assert published == [[rel] for rel in finished]
    # A batched page is published at once: nothing can publish it after a kill.
    assert before_the_stop == (published if lines == LONG_TRANSCRIPT else published[:-1])
    encoder.texts.clear()
    assert catch_up(stored).embedded == 1
    assert encoder.texts and not any(speakers[rel] in text for text in encoder.texts for rel in finished)


def test_a_stop_between_the_batches_of_a_transcript_stores_no_half_cut(stored, writer, encoder, monkeypatch):
    """A stop that waits for the whole transcript, minutes later, or one taken for a failed encode, after
    which the page keeps a cut that knows no topics."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    before = chunk_texts(stored, ALPHA)
    commit(writer, timed_transcript(LONG_TRANSCRIPT))
    stop = threading.Event()

    def stop_halfway(texts):
        if any(f"reads mark {LONG_TRANSCRIPT // 2} " in text for text in texts):
            stop.set()

    encode_in_turns(monkeypatch, encoder, stop_halfway)
    encoder.texts.clear()

    with pytest.raises(foreground_priority.BulkCancelled):
        vectors.drain(stored, stop=stop)

    assert LONG_TRANSCRIPT // 2 - 100 < len(encoder.texts) < LONG_TRANSCRIPT // 2 + 100, "it ended in the middle"
    assert chunk_texts(stored, ALPHA) == before
    assert index_of(stored).store_stamps([ALPHA])[ALPHA].sha256 != stored_sha(stored, ALPHA)
    assert runtime_resources.semantic_preparation_status()["reserved_bytes"] == 0
    assert runtime_resources._process_gate().admitted_count() == 0

    assert catch_up(stored).embedded == 1
    stamp = index_of(stored).store_stamps([ALPHA])[ALPHA]
    assert (stamp.owed, stamp.sha256) == (False, stored_sha(stored, ALPHA))


@pytest.mark.parametrize("owed", [True, False], ids=["owed", "new"])
def test_a_save_during_a_long_transcript_is_embedded_before_the_next_one(stored, writer, encoder, monkeypatch, owed):
    """Recordings that one turn takes one after another, minutes each: a note saved meanwhile stays out
    of the search by meaning until the last of them is done."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    commit(writer, note("Alpha", "The first text of the note."))
    if owed:
        catch_up(stored)  # else the older build would refuse the note too
    first, second = "Knowledge Base/Notes/Watch 1.md", "Knowledge Base/Notes/Watch 2.md"
    for rel in (first, second):
        if owed:
            park_as_an_older_build(stored, writer, timed_transcript(LONG_TRANSCRIPT), rel)
        else:
            commit(writer, timed_transcript(LONG_TRANSCRIPT), rel)

    def save_once(_rel):
        if len(tried) == 1:
            commit(writer, HARBOUR)

    tried = watch_pages(monkeypatch, save_once)
    assert vectors.drain(stored).more
    assert len(tried) == 1

    catch_up(stored)
    catch_up(stored)  # the next poll, which takes the pages that are still owed
    assert tried == ([first, ALPHA, second] if owed else [second, ALPHA, first])


def imported(number: int) -> str:
    return f"Knowledge Base/Notes/Imported {number:02}.md"


def import_pages(writer_, numbers) -> list[str]:
    """What an import leaves: more pages than a turn takes, all saved by one command."""
    write.commit(writer_, write.StoreChange(write.Origin.GOVERNED, "import", puts=tuple(
        write.PagePut(imported(number), note(f"Imported {number}", f"Buoy {number} was moored.")) for number in numbers
    )))
    return [imported(number) for number in numbers]


@pytest.fixture
def small_turns(monkeypatch):
    """Turns of four pages that read six audit rows, so that a short import is a long backlog."""
    monkeypatch.setattr(vectors, "PAGES_PER_TURN", 4)
    monkeypatch.setattr(vectors, "OPENINGS_PER_PUBLICATION", 4)
    return {"pages": 4, "audit_rows": 6}


@pytest.fixture
def no_openings(monkeypatch):
    """Turns as they are once every waiting page has its opening: these imported pages are as short as one, and the
    drain would encode them all in the place of their openings."""
    monkeypatch.setattr(vectors, "_look_ahead", lambda *_args: None)


def proven(root, rel: str) -> bool:
    stamp = index_of(root).store_stamps([rel]).get(rel)
    return stamp is not None and not stamp.owed and stamp.sha256 == stored_sha(root, rel)


def test_a_save_during_a_long_import_gets_its_vectors_in_the_next_turn(stored, writer, encoder, monkeypatch, small_turns):
    """A note saved while an import waits stays out of the search by meaning for the hours that the whole import
    takes, also when the import saves more pages after it."""
    catch_up(stored)
    pages = [*import_pages(writer, range(20)), ALPHA, *map(imported, range(20, 30))]
    commit(writer, HARBOUR)
    import_pages(writer, range(20, 30))
    found = []
    tried = watch_pages(monkeypatch, lambda _rel: found.append(proven(stored, ALPHA)))

    vectors.drain(stored, **small_turns)
    assert (tried[0], found[:2]) == (ALPHA, [False, True]), "nor does it wait for the page behind it"
    assert not all(proven(stored, rel) for rel in pages)

    catch_up(stored, **small_turns)
    assert all(proven(stored, rel) for rel in pages)
    assert sorted(tried) == sorted(pages), "each page is embedded once, and none is passed over"
    with read.snapshot(stored) as view:
        assert index_of(stored).store_cursor()[1] == vectors._audit_head(view)


def test_a_page_renamed_or_deleted_during_a_long_import_keeps_its_vectors_or_loses_them(
    stored, writer, encoder, small_turns
):
    """A move read before the rows of its old path: the page is encoded again, or the old path stays in the search."""
    catch_up(stored)
    old_texts = chunk_texts(stored, BETA)
    pages = import_pages(writer, range(20))
    renamed = "Knowledge Base/Notes/Renamed.md"
    moves = (write.PageMove(BETA, MOVED), write.PageMove(pages[0], renamed))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "tidy", moves=moves))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "remove", deletes=(write.PageDelete(ALPHA),)))
    encoder.texts.clear()

    vectors.drain(stored, **small_turns)
    assert chunk_texts(stored, MOVED) == old_texts and proven(stored, renamed)
    assert not set(old_texts) & set(encoder.texts), "the new path reused the old path's vectors"

    catch_up(stored, **small_turns)
    assert sum("Buoy 0 " in text for text in encoder.texts) == 1, "a page moved before its turn is encoded once"
    stamps = index_of(stored).store_stamps()
    assert not {ALPHA, BETA, pages[0]} & {*stamps, *index_of(stored).row_paths()}
    assert all(proven(stored, rel) for rel in [MOVED, renamed, *pages[1:]])


def test_steady_saves_during_slow_turns_neither_wait_for_a_whole_turn_nor_stop_the_import(
    stored, writer, encoder, monkeypatch, small_turns, no_openings
):
    """On a slow machine one turn takes many minutes, so a save must not wait for its end. If each save went before
    a page of the import, a page that is saved again and again would hold the import for ever. And the turn goes on
    after each save: an overloaded machine rests after a turn, so many short ones would leave the import no time."""
    monkeypatch.setattr(vectors, "SAVE_WAITS_SECONDS", 0.0)
    turns = small_turns | {"pages": 12}
    catch_up(stored)
    pages = import_pages(writer, range(20))
    commit(writer, HARBOUR)
    tried = watch_pages(monkeypatch, lambda _rel: commit(writer, HARBOUR + b"\nLine %d.\n" % len(tried)))

    assert vectors.drain(stored, **turns).more
    assert (tried[::2], tried[1::2]) == ([ALPHA] * 6, pages[:6]), "one page of the import after each save"
    for _ in pages:
        if not all(proven(stored, rel) for rel in pages):
            vectors.drain(stored, **turns)
    assert all(proven(stored, rel) for rel in pages)


def test_a_save_ends_a_plan_whose_pages_are_slow_only_together(
    stored, writer, encoder, monkeypatch, small_turns, no_openings
):
    """Each page stays far under the limit of a turn, and a clock that starts again at each page never reaches it: the
    save would wait for the whole plan."""
    now = [1_000_000.0]
    monkeypatch.setattr(vectors, "time", SimpleNamespace(monotonic=lambda: now[0]))
    catch_up(stored)
    import_pages(writer, range(20))

    def slowly(_rel):
        now[0] += vectors.SAVE_WAITS_SECONDS * 0.4
        if len(tried) == 1:
            commit(writer, HARBOUR)

    tried = watch_pages(monkeypatch, slowly)
    vectors.drain(stored, **small_turns | {"pages": 12})
    assert tried.index(ALPHA) == 3, "the save goes before the fourth page, when the turn has passed its limit"


def test_notes_saved_again_and_again_do_not_hold_up_an_import(stored, writer, encoder, monkeypatch):
    """Twelve notes saved in rotation are always the newest pages without vectors. If they also took the place that
    a turn keeps for the import, its pages would wait until the saves stop."""
    monkeypatch.setattr(vectors, "SAVE_WAITS_SECONDS", 0.0)
    monkeypatch.setattr(vectors, "PAGES_PER_TURN", 12)
    catch_up(stored)
    before = index_of(stored).store_cursor()

    def save(number):
        log = f"Log {number % 12:02}"
        commit(writer, note(log, f"Line {number} of the log."), f"Knowledge Base/Notes/{log}.md")

    pages = import_pages(writer, range(2))
    for number in range(12):
        save(number)
    pages += import_pages(writer, range(2, 14))
    tried = watch_pages(monkeypatch, lambda _rel: save(12 + len(tried)))

    for _ in range(16):
        if not all(proven(stored, rel) for rel in pages) or index_of(stored).store_cursor() == before:
            vectors.drain(stored, pages=4, audit_rows=14)
    assert all(proven(stored, rel) for rel in pages)
    assert index_of(stored).store_cursor() > before


def test_the_newer_pages_of_an_import_do_not_end_its_plan_but_a_save_does(
    stored, writer, encoder, monkeypatch, small_turns, no_openings
):
    """An import that still files pages would else end the plan after each two of its own."""
    monkeypatch.setattr(vectors, "SAVE_WAITS_SECONDS", 0.0)
    catch_up(stored)
    import_pages(writer, range(20))

    def more_saves(_rel):
        import_pages(writer, [20 + len(tried)])
        if len(tried) == 3:
            commit(writer, HARBOUR)

    tried = watch_pages(monkeypatch, more_saves)
    vectors.drain(stored, **small_turns | {"pages": 5})
    assert tried == [imported(19), imported(0), imported(18), ALPHA, imported(1)]


def test_a_note_goes_first_after_many_edits_by_the_same_command(stored, writer, encoder, monkeypatch):
    """Each edit also saves a record of the page's history, which never gets vectors. Counted as pages that wait,
    these records make a person's own edits look like an import, and the next note waits behind the real one."""
    history = compiled_history.history_dir("evermatter://memory/00000000-0000-4000-8000-000000000001")
    saved = "Knowledge Base/Notes/Zz.md"

    def edit(*puts):
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "edit", puts=tuple(write.PagePut(rel, body) for rel, body in puts)
        ))

    catch_up(stored)
    for number in range(40):
        edit(
            ((ALPHA, BETA)[number % 2], note("Edited", f"Line {number}.")),
            (f"{history}/{number}.json", b'{"version": %d}\n' % number),
        )
        import_pages(writer, [number])
    edit((saved, note("Zz", "A new buoy was moored.")))
    import_pages(writer, [40, 41])
    tried = watch_pages(monkeypatch)

    vectors.drain(stored, pages=1)
    assert tried == [saved]


@pytest.mark.parametrize("audit_rows", [6, 256], ids=["backlog", "few_rows"])
def test_notes_saved_together_do_not_wait_for_the_import_pages_behind_them(
    stored, writer, encoder, monkeypatch, small_turns, audit_rows
):
    """Three notes saved together, of which one is found by meaning at once and the others many import pages later."""
    catch_up(stored)
    import_pages(writer, range(10))
    notes = [ALPHA, BETA, "Knowledge Base/Notes/Zz.md"]
    for number, rel in enumerate(notes):
        commit(writer, note(f"Watch {number}", f"The keeper logged buoy {number}."), rel)
    ready = []
    tried = watch_pages(monkeypatch, lambda _rel: ready.append(sum(proven(stored, rel) for rel in notes)))

    vectors.drain(stored, pages=6, audit_rows=audit_rows)
    behind = 1 + max(tried.index(rel) for rel in notes)
    assert tried[0] == notes[-1] and behind <= vectors.SAVES_FIRST_PER_TURN
    assert ready[behind] == len(notes)


def test_a_saved_page_that_fails_does_not_stop_the_import_and_is_tried_again(stored, writer, encoder, small_turns):
    """The page that goes first fails: the import stops behind it, or nothing ever tries the page again."""
    catch_up(stored)
    pages = import_pages(writer, range(12))
    commit(writer, HARBOUR)
    encoder.refuse = "harbour"

    vectors.drain(stored, **small_turns)
    assert index_of(stored).store_stamps([ALPHA])[ALPHA].owed and ALPHA in vectors.withheld(stored, index_of(stored))
    assert sum(proven(stored, rel) for rel in pages) >= small_turns["pages"] - 1

    encoder.refuse = None
    catch_up(stored, **small_turns)
    catch_up(stored)  # the next poll, which takes the pages that are still owed
    assert all(proven(stored, rel) for rel in [ALPHA, *pages])


def test_steady_saves_do_not_keep_a_first_pass_from_its_end(stored, writer, encoder, monkeypatch):
    """The cursor moves only after every page of the first pass. Until then each search compares all stored pages."""
    monkeypatch.setattr(vectors, "SAVE_WAITS_SECONDS", 0.0)
    import_pages(writer, range(6))
    tried = watch_pages(monkeypatch, lambda _rel: commit(writer, HARBOUR + b"\nLine %d.\n" % len(tried)))

    vectors.drain(stored)
    assert index_of(stored).store_cursor() is not None


def test_a_save_during_the_first_pass_goes_before_the_pages_of_the_pass(stored, writer, encoder):
    """After a restore the first pass takes hours on a large vault, and it goes by path."""
    saved = "Knowledge Base/Notes/Zz.md"
    vectors.drain(stored, pages=1)
    commit(writer, note("Zz", "A new buoy was moored."), saved)

    assert vectors.drain(stored, pages=1).more
    assert index_of(stored).store_cursor() is None
    assert proven(stored, saved)


@pytest.mark.parametrize("count", OLDER_COUNTS)
def test_a_page_that_an_older_build_parked_gets_its_vectors_after_the_update(
    stored, writer, encoder, monkeypatch, count
):
    """A parked page waits for changed bytes, and a finished recording never changes: without a new
    attempt, the update that can index it would leave it out for good."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    park_as_an_older_build(stored, writer, timed_transcript(LONG_TRANSCRIPT), count=count)
    tried = watch_pages(monkeypatch)

    assert catch_up(stored).embedded == 1
    catch_up(stored)

    assert tried == [ALPHA]
    stamp = index_of(stored).store_stamps([ALPHA])[ALPHA]
    assert (stamp.owed, stamp.sha256) == (False, stored_sha(stored, ALPHA))
    assert ALPHA in hit_paths(stored, "harbour chart")


@pytest.mark.parametrize("count", OLDER_COUNTS)
def test_a_parked_page_that_still_does_not_fit_is_tried_once_per_update_and_after_a_rollback(
    stored, writer, encoder, monkeypatch, count
):
    """A retry at each turn or each start would load the model for a page that can never fit. A
    marker that the older build does not know would hide what that build parks after a rollback."""
    monkeypatch.setenv("EVERMATTER_SEMANTIC_SEGMENTS", "1")
    catch_up(stored)
    park_as_an_older_build(stored, writer, timed_transcript(ENDLESS_TRANSCRIPT), count=count)
    # Its bytes alone go over the budget, so it is refused before its rows are asked for: watch the page itself.
    real, tried = vectors._prepare, []

    def prepare(root, index, rel, *arguments, **keywords):
        tried.append(rel)
        return real(root, index, rel, *arguments, **keywords)

    monkeypatch.setattr(vectors, "_prepare", prepare)

    assert catch_up(stored).owed == 1
    catch_up(stored)
    embeddings.clear_embedding_indexes()  # as a restart: only the sidecar says what was tried
    catch_up(stored)

    assert tried == [ALPHA]
    assert index_of(stored).store_stamps([ALPHA])[ALPHA].owed, "the failure stays visible"
    assert attempts_of(stored, ALPHA) > max(OLDER_COUNTS), "an older build reads it as parked too"

    # The older build is back and parks the page by its own count; then the update returns.
    sidecar_execute(stored, "UPDATE store_page_vectors SET attempts = ? WHERE file_path = ?", count, ALPHA)
    catch_up(stored)
    catch_up(stored)
    assert tried == [ALPHA, ALPHA]


@pytest.mark.parametrize("count", OLDER_COUNTS)
def test_a_parked_page_whose_retry_fails_for_another_reason_is_an_ordinary_failed_page(
    stored, writer, encoder, monkeypatch, count
):
    """A failure that keeps the parked count puts the page behind every other failed page for good,
    and one that parks it again ends its only retry on a fault that passes."""
    catch_up(stored)
    park_as_an_older_build(stored, writer, HARBOUR, count=count)
    encoder.refuse = "harbour"

    assert vectors.drain(stored).owed == 1
    assert attempts_of(stored, ALPHA) == 1

    encoder.refuse = None
    catch_up(stored)
    assert not index_of(stored).store_stamps([ALPHA])[ALPHA].owed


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


def statement_page(number, statements):
    lines = "".join(f"- [fact] item {number} {line}\n" for line in range(statements))
    return put(f"Knowledge Base/Notes/Long {number}.md", f"---\ntitle: Long {number}\ntype: note\n---\n{lines}".encode())


def test_rows_that_wait_for_publication_stay_inside_the_preparation_budget(stored, writer, encoder, monkeypatch):
    """Defect: a page's reservation ended before its rows were published, so eight long pages waited uncounted."""
    catch_up(stored)
    for number in range(8):
        write.commit(writer, statement_page(number, 900))
    publish, batches = EmbeddingIndex.upsert_batch, []

    def spy(self, replacements, units, **keywords):
        held = sum(vectors_.nbytes for _path, _chunks, vectors_, _mtime in replacements)
        held += sum(vectors_.nbytes for _state, vectors_, _mtime in units)
        batches.append((len(units), held, runtime_resources.semantic_preparation_status()["reserved_bytes"]))
        return publish(self, replacements, units, **keywords)

    monkeypatch.setattr(EmbeddingIndex, "upsert_batch", spy)
    gc.collect()
    tracemalloc.start()
    try:
        drained = catch_up(stored)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert drained.embedded == 8 and drained.owed == 0
    assert peak <= runtime_resources.SEMANTIC_PREPARATION_BYTES
    assert all(reserved >= 2 * held for _pages, held, reserved in batches)
    assert runtime_resources.semantic_preparation_status()["reserved_bytes"] == 0


def test_short_pages_are_still_published_together(stored, writer, encoder, monkeypatch):
    catch_up(stored)
    for number in range(4):
        write.commit(writer, statement_page(number, 2))
    publish, sizes = EmbeddingIndex.upsert_batch, []
    monkeypatch.setattr(EmbeddingIndex, "upsert_batch", lambda self, replacements, units, **keywords: (
        sizes.append(len(units)), publish(self, replacements, units, **keywords)))

    catch_up(stored)

    assert sizes == [4]


def test_a_change_of_model_publishes_the_new_pages_rows_under_their_own_reservation(
    stored, writer, encoder, monkeypatch,
):
    """Defect: publishing the older model's pages also gave back the share of the first page of the new one."""
    catch_up(stored)
    for number in range(2):
        write.commit(writer, statement_page(number, 2))
    prepare, publish, models, seen = vectors._prepare, EmbeddingIndex.upsert_batch, [], []

    def each_page_by_another_model(*arguments, **keywords):
        stamp, rows = prepare(*arguments, **keywords)
        models.append(rows.producer)
        return stamp, rows._replace(producer=f"model {len(models)}")

    def spy(self, replacements, units, **keywords):
        seen.append(runtime_resources.semantic_preparation_status()["reserved_bytes"])
        return publish(self, replacements, units, **{**keywords, "identity": models[0]})

    monkeypatch.setattr(vectors, "_prepare", each_page_by_another_model)
    monkeypatch.setattr(EmbeddingIndex, "upsert_batch", spy)
    drained = vectors.drain(stored)

    assert drained.embedded == 2 and len(seen) == 2 and min(seen) > 0
    assert runtime_resources.semantic_preparation_status()["reserved_bytes"] == 0


def test_a_turn_that_ends_in_an_error_gives_its_reservation_back(stored, writer, encoder, monkeypatch):
    catch_up(stored)
    for number in range(2):
        write.commit(writer, statement_page(number, 2))
    prepare, calls = vectors._prepare, []

    def fails_on_the_second_page(*arguments, **keywords):
        calls.append(arguments)
        if len(calls) == 2:
            assert runtime_resources.semantic_preparation_status()["reserved_bytes"] > 0
            raise RuntimeError("the turn ends here")
        return prepare(*arguments, **keywords)

    monkeypatch.setattr(vectors, "_prepare", fails_on_the_second_page)
    with pytest.raises(RuntimeError, match="the turn ends here"):
        vectors.drain(stored)

    assert runtime_resources.semantic_preparation_status()["reserved_bytes"] == 0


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


@pytest.mark.parametrize("fails", ["prepare", "publish"])
def test_a_page_that_fails_after_a_long_attempt_rests_in_proportion(stored, writer, encoder, monkeypatch, fails):
    """A page that fails for good after minutes of encoding: tried at every idle poll, it keeps a core busy for ever.
    One that fails at once costs nothing, so it is tried at every poll and recovers as soon as the encoder does."""
    now = [1_000_000.0]
    monkeypatch.setattr(vectors, "time", SimpleNamespace(monotonic=lambda: now[0]))
    slow = [f"Knowledge Base/Notes/Aa{number}.md" for number in range(vectors.OWED_RETRIES_PER_TURN)]
    quick = "Knowledge Base/Notes/Zz.md"
    catch_up(stored)
    publish = EmbeddingIndex.upsert_batch
    mended = set()

    def attempt(rel):
        if rel in slow:
            now[0] += 100.0
        if (rel == quick or fails == "prepare") and rel in {*slow, quick} - mended:
            raise RuntimeError("this page fails")

    def refuse_publication(self, replacements, *args, **kwargs):
        if set(slow) - mended & kwargs["store_stamps"].keys():
            raise RuntimeError("this page fails")
        return publish(self, replacements, *args, **kwargs)

    tried = watch_pages(monkeypatch, attempt)
    if fails == "publish":
        monkeypatch.setattr(EmbeddingIndex, "upsert_batch", refuse_publication)
    for rel in (*slow, quick):
        commit(writer, note(Path(rel).stem, "kettle"), rel)
    catch_up(stored, publication=1)
    assert sorted(tried) == [*slow, quick]

    def polls(seconds):
        tried.clear()
        until = now[0] + seconds
        while now[0] < until:
            now[0] += 30.0
            vectors.drain(stored, publication=1)
        return tried

    polls(900.0)
    assert all(tried.count(rel) == vector_coverage.FAILED_ATTEMPTS - 1 for rel in slow), "a passing cause costs no rest"
    assert set(polls(900.0)) == {quick}, "a resting page neither runs nor keeps the page behind it waiting"
    assert tried.count(quick) == 30
    assert set(polls(1200.0)) == {*slow, quick}
    assert all(tried.count(rel) == 1 for rel in slow)

    mended.update([slow[0], quick])
    commit(writer, note("Aa0", "kettle again"), slow[0])
    vectors.drain(stored, publication=1)
    vectors.drain(stored, publication=1)
    stamps = index_of(stored).store_stamps([slow[0], quick])
    assert not stamps[slow[0]].owed, "new bytes do not wait for the old bytes' rest"
    assert not stamps[quick].owed
    with closing(sqlite3.connect(index_of(stored).path)) as database, database:
        database.execute("UPDATE store_page_vectors SET owed = 1 WHERE file_path = ?", (slow[0],))
    tried.clear()
    vectors.drain(stored, publication=1)
    assert slow[0] in tried, "a page that succeeded has no rest left"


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


def rehearsal_child(program, root, stdin=None):
    """One of the acceptance run's child programs on ``root``, as the run starts it."""
    done = subprocess.run(
        [sys.executable, "-c", program, str(root)], input=json.dumps(stdin),
        capture_output=True, text=True, timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


def test_the_acceptance_run_checks_the_queue_of_a_migration_against_its_tables_and_a_fresh_resolution(vault):
    """The re-migrated store row must see a page queued too many or too few, and a settled page whose
    scope set is not the one that a fresh resolution gives."""
    from test_store_mode_rehearsal_preflight import rehearsal

    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance import scope_sets
    from evermatter.vault_store import rederive, scope_pass

    (vault / BETA).write_text("---\ntitle: Beta\ntype: note\nsensitivity: [health]\n---\n# Beta\n\nA tide table.\n")
    migration.build_indexes(vault)
    assert migration.migrate_apply(vault) == 0

    checked = rehearsal_child(rehearsal._VERIFY_CHILD, vault)

    assert checked["differences"] == []
    assert BETA in checked["scope_rows_queued"] and ALPHA not in checked["scope_rows_expected"]
    assert rehearsal.queue_mismatch(checked) == ([], [])
    queued = checked["scope_rows_queued"]
    assert rehearsal_child(rehearsal._SCOPE_QUEUE_CHILD, vault, queued)["left"] == queued

    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        held, retry = CollectionWriter(vault, handle), scope_pass.Retry()
        while scope_pass.settle(vault, held, retry) == rederive.ADVANCED:
            pass
    settled = rehearsal_child(rehearsal._SCOPE_QUEUE_CHILD, vault, queued)
    assert (settled["left"], settled["differs"], settled["unchecked"]) == ([], [], [])

    with closing(sqlite3.connect(connection.store_path(vault))) as store, store:
        store.execute("INSERT INTO scope_set(scope_set_id, scope_ids) VALUES ('other', '[\"other\"]')")
        assert store.execute(
            "UPDATE page_scope_set SET scope_set_id = 'other' WHERE path = ? AND state = ?",
            (BETA, scope_sets.RESOLVED),
        ).rowcount == 1
    assert rehearsal_child(rehearsal._SCOPE_QUEUE_CHILD, vault, queued)["differs"] == [BETA]


def scoped_vault(root, selector, *, video_block):
    """A vault with a scope by `selector`, a health page, a page with a relationships block and a video with a frame.

    `video_block` gives the video's page a block too, so its frame inherits from a page whose block migration strips.
    """
    from test_vault_store_readers import restrict_external

    from evermatter.vault_store import relationship_files

    notes, video = root / "Knowledge Base/Notes", root / "Knowledge Base/Evidence/Video"
    (root / BETA).write_text("---\ntitle: Beta\ntype: note\nsensitivity: [health]\n---\n# Beta\n\nA tide table.\n")
    clip = b"---\ntitle: Clip\ntype: source\n---\n\nA clip.\n"
    (video / "clip.mp4.frames").mkdir(parents=True, exist_ok=True)
    (video / "clip.mp4").write_bytes(b"\0video")
    # A block that counts no relationship: a relations file would make the migration derive its pages when it ends.
    lines = ["### Stored relationships"]
    (video / "clip.mp4.md").write_bytes(relationship_files.splice_block(clip, lines) if video_block else clip)
    (video / "clip.mp4.frames/scene-001.jpg.md").write_text(
        "---\ntitle: Frame\ntype: source\nparent_media: Knowledge Base/Evidence/Video/clip.mp4\n---\n\nA frame.\n"
    )
    plain = b"---\ntitle: Linked\ntype: note\n---\n# Linked\n\nA harbour walk.\n"
    (notes / "Linked.md").write_bytes(relationship_files.splice_block(plain, lines))
    restrict_external(root, selector)
    migration.build_indexes(root)
    assert migration.migrate_apply(root) == 0


def run_the_store_passes(root, *, registry=True):
    """What a served store does between two requests: the lineage pass and the scope pass, to their end. First a
    ``registry`` pass, which derives every page again and with them the listed files outside the store."""
    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.vault_store import rederive, scope_pass, sensitivity_lineage

    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        held, retry = CollectionWriter(root, handle), scope_pass.Retry()
        if registry:
            with handle.transaction() as tx:
                revision = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()[0]
                rederive.record_overlay_change(tx, revision + 1)
        for _ in range(100):
            outcomes = (
                rederive.settle(root, held), sensitivity_lineage.settle(root, held), scope_pass.settle(root, held, retry)
            )
            if rederive.ADVANCED not in outcomes:
                return
    raise AssertionError("the store passes never ended")


def store_table_reports(root):
    """The lineage comparison and the snapshot of the kept rows and unit aliases, as the run reads them. Nothing
    is rolled back here, so the snapshot before a rollback is the snapshot after it."""
    from test_store_mode_rehearsal_preflight import rehearsal

    kept = rehearsal_child(rehearsal._KEPT_ROWS_CHILD, root, rehearsal.SNAPSHOT_COLUMNS)
    return {
        "lineage_after_serving": rehearsal_child(rehearsal._LINEAGE_CHILD, root),
        "kept_rows_before": kept,
        "kept_rows_after": kept,
    }


def scope_row_check(root, checked, tables=None, early=None):
    """The re-migrated store row from the acceptance run's own children, as the run reads them after serving."""
    from test_store_mode_rehearsal_preflight import rehearsal

    report = {
        "after_migrate": checked,
        "scope_rows_before_serving": early or {"compared": 0, "open": [], "unchecked": []},
        "scope_pass_after_serving": rehearsal_child(rehearsal._SCOPE_PASS_CHILD, root),
        "scope_queue_after_serving": rehearsal_child(rehearsal._SCOPE_QUEUE_CHILD, root, checked["scope_rows_queued"]),
        **(tables or store_table_reports(root)),
    }
    return (*rehearsal.remigrated_store_verdict(report), report["scope_queue_after_serving"])


CITER = "Knowledge Base/Notes/Citer.md"


def copy_database(source, target):
    with closing(sqlite3.connect(source)) as held, closing(sqlite3.connect(target)) as into:
        held.backup(into)


def damaged(store, *statements):
    """Run each statement on the store, in one transaction, and return the rows that the last one changed."""
    with closing(sqlite3.connect(store)) as conn, conn:
        return [conn.execute(statement).rowcount for statement in statements][-1]


@pytest.fixture(scope="module")
def scoped_build(tmp_path_factory):
    """`scoped_vault` under a class policy, built once, with its store saved as migrated and as its passes leave it.

    A module fixture runs before the function ones that isolate a test, so its build isolates itself.
    """
    from test_store_mode_rehearsal_preflight import rehearsal

    from evermatter import init, kbdir
    from evermatter.collection_store import connection

    base = tmp_path_factory.mktemp("scoped-build")
    with loopback_coordinator(base) as url, pytest.MonkeyPatch.context() as process:
        process.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
        process.setenv("EVERMATTER_CONFIG_PATH", str(base / "no-such-exomem-config.json"))
        process.setenv("EVERMATTER_WARM_COALESCE_SECONDS", "0")
        process.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED)
        migration.patch_store_mode(base, process, url)
        kbdir.unbind()
        with library_scope():
            root = migration.file_mode_vault(base)
            # A citation, so that the lineage holds a claim, an edge and a class that a page has from another.
            (root / CITER).write_text(
                "---\ntitle: Citer\ntype: note\nsources: ['[[Beta]]']\n---\n# Citer\n\nReads the tide table.\n"
            )
            scoped_vault(root, 'sensitivity: ["health"]', video_block=True)
            store = connection.store_path(root)
            copy_database(store, base / "migrated.sqlite")
            checked = rehearsal_child(rehearsal._VERIFY_CHILD, root)
            run_the_store_passes(root)
            copy_database(store, base / "served.sqlite")
        stop_writer()
        kbdir.unbind()
    return SimpleNamespace(base=base, root=root, store=store, checked=checked)


@pytest.fixture
def scoped_store(scoped_build, monkeypatch, coordinator_url):  # noqa: F811
    """`scoped_build` with the owner's environment for this test, its store as the passes left it."""
    migration.patch_store_mode(scoped_build.base, monkeypatch, coordinator_url)
    copy_database(scoped_build.base / "served.sqlite", scoped_build.store)
    with library_scope():
        yield scoped_build
    stop_writer()


def test_the_acceptance_run_passes_the_store_that_each_damage_starts_from(scoped_store):
    verdict, reason, settled = scope_row_check(scoped_store.root, scoped_store.checked)

    assert verdict == "pass", (reason, settled)


def test_the_acceptance_run_checks_every_scope_row_after_serving_under_a_class_policy(scoped_store):
    """A class policy leaves migration no scope row to diff: a missing row, a wrong one and a pass that never ran
    must each fail the row after serving, on a page that migration did not queue as on one it did."""
    from test_store_mode_rehearsal_preflight import rehearsal

    vault, checked = scoped_store.root, scoped_store.checked
    copy_database(scoped_store.base / "migrated.sqlite", scoped_store.store)
    linked = "Knowledge Base/Notes/Linked.md"
    assert checked["class_policy"] is True
    assert sorted(checked["compared_tables"]) == sorted(rehearsal.DERIVED_TABLES)
    assert checked["file_tables_wrong"] == {}
    assert checked["scope_rows_held"] == {"page_scope_set": 0, "scope_set": 0}
    assert linked in checked["scope_rows_queued"] and ALPHA not in checked["scope_rows_queued"]
    assert rehearsal.queue_mismatch(checked) == ([], [])

    verdict, reason, _ = scope_row_check(vault, checked)
    assert verdict == "fail" and "the scope pass did not finish" in reason, reason

    run_the_store_passes(vault)
    tables = store_table_reports(vault)
    verdict, reason, settled = scope_row_check(vault, checked, tables)
    assert verdict == "pass", (reason, settled)
    with closing(sqlite3.connect(scoped_store.store)) as store:
        stored = store.execute("SELECT COUNT(*) FROM store_pages").fetchone()[0]
    assert settled["compared"] == stored > len(checked["scope_rows_queued"])
    with closing(sqlite3.connect(scoped_store.store)) as store:
        # The check compares something: the health page's row names the class scope.
        assert store.execute(
            "SELECT t.scope_ids FROM page_scope_set s JOIN scope_set t ON t.scope_set_id = s.scope_set_id "
            "WHERE s.path = ?", (BETA,)
        ).fetchone() == ('["01ARZ3NDEKTSV4RRFFQ69G5FAV"]',)

    with closing(sqlite3.connect(scoped_store.store)) as store, store:
        row = store.execute("SELECT * FROM page_scope_set WHERE path = ?", (ALPHA,)).fetchone()
        assert store.execute("DELETE FROM page_scope_set WHERE path = ?", (ALPHA,)).rowcount == 1
    verdict, _, settled = scope_row_check(vault, checked, tables)
    assert (verdict, settled["differs"]) == ("fail", [ALPHA])

    with closing(sqlite3.connect(scoped_store.store)) as store, store:
        store.execute(f"INSERT INTO page_scope_set VALUES ({','.join('?' * len(row))})", row)
        store.execute("INSERT INTO scope_set(scope_set_id, scope_ids) VALUES ('other', '[\"other\"]')")
        assert store.execute(
            "UPDATE page_scope_set SET scope_set_id = 'other' WHERE path = ? AND state = 'resolved'", (ALPHA,)
        ).rowcount == 1
    verdict, _, settled = scope_row_check(vault, checked, tables)
    assert (verdict, settled["differs"]) == ("fail", [ALPHA])


def test_a_scope_row_from_before_serving_fails_only_when_it_is_too_open(scoped_store):
    """The migration derives some pages itself when it ends, so a store in good order can hold their rows."""
    from test_store_mode_rehearsal_preflight import rehearsal

    vault, store = scoped_store.root, scoped_store.store
    copy_database(scoped_store.base / "migrated.sqlite", store)
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("ATTACH ? AS served", (str(scoped_store.base / "served.sqlite"),))
        for table in rehearsal.SCOPE_ROW_TABLES:
            conn.execute(f"INSERT INTO {table} SELECT * FROM served.{table}" + (
                " WHERE path IN (?, ?)" if table == "page_scope_set" else ""
            ), (ALPHA, BETA) if table == "page_scope_set" else ())
    checked = rehearsal_child(rehearsal._VERIFY_CHILD, vault)
    assert checked["scope_rows_held"]["page_scope_set"] == 2
    early = rehearsal_child(rehearsal._SCOPE_QUEUE_CHILD, vault, None)
    assert (early["compared"], early["open"], early["unchecked"]) == (2, [], [])

    # The health page's row says that no scope holds it.
    alpha_set = f"(SELECT scope_set_id FROM page_scope_set WHERE path = '{ALPHA}')"
    assert damaged(store, f"UPDATE page_scope_set SET scope_set_id = {alpha_set} WHERE path = '{BETA}'") == 1
    opened = rehearsal_child(rehearsal._SCOPE_QUEUE_CHILD, vault, None)
    assert opened["open"] == [BETA]
    # A stricter row waits for the service and shows nothing.
    assert damaged(store, f"UPDATE page_scope_set SET state = 'unresolved', scope_set_id = NULL WHERE path = '{BETA}'") == 1
    assert rehearsal_child(rehearsal._SCOPE_QUEUE_CHILD, vault, None)["open"] == []

    copy_database(scoped_store.base / "served.sqlite", store)
    tables = store_table_reports(vault)
    assert scope_row_check(vault, checked, tables, early)[0] == "pass"
    verdict, reason, _ = scope_row_check(vault, checked, tables, opened)
    assert verdict == "fail" and "1 scope rows place a page" in reason, reason


#: One damage for each table of the scope rows: rows lost, and rows with a wrong value. `run` repeats the store's
#: own passes after it, as a service that starts on the damaged store does.
_DAMAGE = {
    "page rows lost": ("DELETE FROM page_scope_set", False),
    "page rows wrong": ("UPDATE page_scope_set SET sha256 = 'other'", False),
    "scope sets lost": ("DELETE FROM scope_set", False),
    "scope sets wrong": ("UPDATE scope_set SET scope_ids = '[\"' || scope_set_id || '\"]'", False),
    "items lost": ("DELETE FROM sensitivity_items", True),
    "items of other bytes": ("UPDATE sensitivity_items SET content = 'other'", True),
    "classes lost": ("DELETE FROM sensitivity_support", True),
    "classes wrong": ("UPDATE sensitivity_support SET class = 'financial'", True),
    "pages queued": ("INSERT OR IGNORE INTO scope_set_queue(path) SELECT path FROM store_pages", False),
}


@pytest.mark.parametrize("name", _DAMAGE)
def test_the_acceptance_run_passes_no_store_with_a_damaged_scope_or_class_table(scoped_store, name):
    """The scope rows are derived from the class tables, so a fault there shows on both sides of that comparison:
    a store that lost the class of a health page, or that withholds every page, passed the row."""
    damage, run = _DAMAGE[name]
    assert damaged(scoped_store.store, damage) > 0
    if run:
        damaged(scoped_store.store, "DELETE FROM scope_set_queue", "UPDATE page_scope_set SET epoch = 'earlier'")
        run_the_store_passes(scoped_store.root, registry=False)  # A registry pass would repair the damage.

    verdict, reason, _ = scope_row_check(scoped_store.root, scoped_store.checked)

    assert verdict != "pass", reason


#: A wrong value in each lineage table that the run compares with a fresh derivation.
_LINEAGE_WRONG = {
    "sensitivity_items": "UPDATE sensitivity_items SET content = 'other'",
    "sensitivity_support": "UPDATE sensitivity_support SET class = 'financial'",
    "sensitivity_names": "UPDATE sensitivity_names SET lookup_key = lookup_key || '-other'",
    "sensitivity_claims": "UPDATE sensitivity_claims SET target = target || '-other'",
    "sensitivity_edges": "UPDATE sensitivity_edges SET lookup_key = lookup_key || '-other'",
}


@pytest.mark.parametrize("lost", [True, False], ids=["lost", "wrong"])
@pytest.mark.parametrize("table", _LINEAGE_WRONG)
def test_the_acceptance_run_fails_a_store_that_lost_or_changed_a_lineage_row(scoped_store, table, lost):
    from test_store_mode_rehearsal_preflight import rehearsal

    assert set(_LINEAGE_WRONG) == set(rehearsal.LINEAGE_TABLES)
    assert damaged(scoped_store.store, f"DELETE FROM {table}" if lost else _LINEAGE_WRONG[table]) > 0

    found = rehearsal_child(rehearsal._LINEAGE_CHILD, scoped_store.root)

    verdict, reason = rehearsal.lineage_tables_verdict(found)
    assert verdict == "fail" and table in reason, (reason, found)


OUTSIDE = "Beta.md"
_OUTSIDE_ITEM = f"(SELECT item_id FROM sensitivity_items WHERE key = '{OUTSIDE}')"
_CITER_ITEM = f"(SELECT item_id FROM sensitivity_items WHERE key = '{CITER}')"
_SHORT = f"substr(lookup_key, {len('knowledge base/') + 1})"
_FULL = "lookup_key LIKE 'knowledge base/%'"

#: A store whose lineage also holds a file outside the store, and that file's class on the page that cites it:
#: what then happens to the store or to the file, and the table that the run must name for it.
_BESIDE_AN_OUTSIDE_FILE = {
    "nothing": ((), None, None),
    "the file's item is lost, with what it gave the citing page": (
        (f"DELETE FROM sensitivity_support WHERE class = 'financial' AND item_id = {_CITER_ITEM}",
         f"DELETE FROM sensitivity_edges WHERE {_OUTSIDE_ITEM} IN (citer, target, stater)",
         *(f"DELETE FROM {table} WHERE {column} = {_OUTSIDE_ITEM}" for table, column in (
             ("sensitivity_claims", "stater"), ("sensitivity_names", "item_id"), ("sensitivity_support", "item_id"),
             ("sensitivity_items", "item_id"),
         )),
         "DELETE FROM sensitivity_owed", "DELETE FROM sensitivity_work", "DELETE FROM store_derivation_queue"),
        None, "sensitivity_items",
    ),
    "the file's item lost its class": (
        (f"DELETE FROM sensitivity_support WHERE class = 'financial' AND item_id = {_OUTSIDE_ITEM}",),
        None, "sensitivity_support",
    ),
    "the citing page lost the file's class": (
        (f"DELETE FROM sensitivity_support WHERE class = 'financial' AND item_id = {_CITER_ITEM}",),
        None, "sensitivity_support",
    ),
    "the file's item lost its names": (
        (f"DELETE FROM sensitivity_names WHERE item_id = {_OUTSIDE_ITEM}",), None, "sensitivity_names",
    ),
    "the file changed": ((), "# Beta\n\nAnother text.\n", "sensitivity_items"),
    "the file is gone": ((), "", "sensitivity_items"),
    # The page's file stays on disk, and nothing in the store waits for it.
    "an owned page lost its stored bytes": (
        (f"DELETE FROM store_pages WHERE path = '{ALPHA}'", f"DELETE FROM sensitivity_owed WHERE key = '{ALPHA}'",
         "DELETE FROM store_derivation_queue"),
        None, "sensitivity_items",
    ),
    "a claim that an earlier release wrote": (
        (f"INSERT OR IGNORE INTO sensitivity_claims SELECT stater, {_SHORT}, reverse, target "
         f"FROM sensitivity_claims WHERE {_FULL}",),
        None, "sensitivity_claims",
    ),
}


@pytest.fixture
def outside_file(scoped_store):
    """A labelled Markdown file outside the store that a stored page cites, listed as the importer lists it and then
    derived by the store's passes."""
    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.vault_store import ownership, write

    file = scoped_store.root / OUTSIDE
    assert ownership.classify(OUTSIDE) is not ownership.Ownership.PAGE
    file.write_text("---\ntitle: Beta\ntype: note\nsensitivity: [financial]\n---\n# Beta\n\nA price list.\n")
    try:
        with connection.open_writer(connection.store_path(scoped_store.root), lease_check=lambda: True) as handle:
            write.commit(
                CollectionWriter(scoped_store.root, handle),
                write.StoreChange(write.Origin.GOVERNED, "outside refresh", refresh=(OUTSIDE,)),
            )
        run_the_store_passes(scoped_store.root)
        yield file
    finally:
        file.unlink(missing_ok=True)


@pytest.mark.parametrize("name", _BESIDE_AN_OUTSIDE_FILE)
def test_the_acceptance_run_derives_a_file_outside_the_store_and_excuses_no_other_item(scoped_store, outside_file, name):
    """A lost page passed as a file outside the store, and so did such a file whose item lacked its class."""
    from test_store_mode_rehearsal_preflight import rehearsal

    statements, text, table = _BESIDE_AN_OUTSIDE_FILE[name]
    with closing(sqlite3.connect(scoped_store.store)) as store:
        assert store.execute(
            "SELECT COUNT(*) FROM sensitivity_support WHERE class = 'financial' "
            f"AND item_id IN ({_OUTSIDE_ITEM}, {_CITER_ITEM})"
        ).fetchone() == (2,)
    if statements:
        damaged(scoped_store.store, *statements)
    if text == "":
        outside_file.unlink()
    elif text is not None:
        outside_file.write_text(text)

    tables = store_table_reports(scoped_store.root)
    found = tables["lineage_after_serving"]

    verdict, reason = rehearsal.lineage_tables_verdict(found)
    assert (verdict, found["excused"]) == ("pass" if table is None else "fail", {}), (reason, found)
    assert table is None or table in {*found["lost"], *found["wrong"]}, found
    if table is None:  # The row's other comparison, of the classes, knows the file too.
        verdict, reason, _ = scope_row_check(scoped_store.root, scoped_store.checked, tables)
        assert verdict == "pass", reason


#: The test vault has removed no page, so each table of kept rows gets one row here, and then a change to it.
_KEPT_ROWS = (
    "INSERT INTO sensitivity_retired(lookup_key, class, reverse, name_id) VALUES ('gone', 'health', 0, 'name-1')",
    "INSERT INTO sensitivity_removals(removal_id, item, inherited, unresolved) VALUES ('removal-1', 'gone.md', 0, 1)",
    "INSERT INTO sensitivity_retired_unknown(lookup_key, reverse, removal_id, name_id) "
    "VALUES ('gone', 0, 'removal-1', 'name-1')",
    "INSERT INTO sensitivity_assessments(name_id, prior, assessed, actor, at) "
    "VALUES ('name-1', '[]', '[]', 'owner', '2026-01-01T00:00:00Z')",
)
_KEPT_WRONG = {
    "sensitivity_retired": "UPDATE sensitivity_retired SET class = 'financial'",
    "sensitivity_removals": "UPDATE sensitivity_removals SET item = 'other.md'",
    "sensitivity_retired_unknown": "UPDATE sensitivity_retired_unknown SET reverse = 1",
    "sensitivity_assessments": "UPDATE sensitivity_assessments SET assessed = '[\"health\"]'",
}


@pytest.mark.parametrize("lost", [True, False], ids=["lost", "wrong"])
@pytest.mark.parametrize("table", _KEPT_WRONG)
def test_the_acceptance_run_fails_a_store_that_lost_or_changed_a_row_kept_of_a_removed_page(scoped_store, table, lost):
    from test_store_mode_rehearsal_preflight import rehearsal

    def kept():
        return rehearsal_child(rehearsal._KEPT_ROWS_CHILD, scoped_store.root, rehearsal.KEPT_COLUMNS)

    assert set(_KEPT_WRONG) == set(rehearsal.KEPT_COLUMNS)
    damaged(scoped_store.store, *_KEPT_ROWS)
    before = kept()
    # The assessment log is append-only by trigger, which a damaged store need not have kept.
    assert damaged(
        scoped_store.store,
        f"DROP TRIGGER IF EXISTS {table}_append_only_{'delete' if lost else 'update'}",
        f"DELETE FROM {table}" if lost else _KEPT_WRONG[table],
    ) > 0

    verdict, reason = rehearsal.kept_rows_verdict(before, kept())

    assert verdict == "fail" and reason.startswith(f"{table}: "), reason


@pytest.mark.parametrize("lost", [True, False], ids=["lost", "wrong"])
def test_the_acceptance_run_fails_a_store_that_lost_or_changed_a_unit_alias(scoped_store, lost):
    from test_store_mode_rehearsal_preflight import rehearsal

    def held():
        return rehearsal_child(rehearsal._KEPT_ROWS_CHILD, scoped_store.root, rehearsal.SNAPSHOT_COLUMNS)

    # The test vault has no unit alias, so it gets one here, and a second unit to rebind it to.
    damaged(
        scoped_store.store,
        "INSERT INTO store_unit_ids(id, parent_path, anchor) "
        "VALUES ('alias-unit', 'Knowledge Base/Notes/Linked.md', 'kept')",
        "INSERT INTO store_unit_ids(id, parent_path, anchor) "
        "VALUES ('other-unit', 'Knowledge Base/Notes/Linked.md', 'other')",
        "INSERT INTO store_unit_aliases(old_ref, unit_id) VALUES ('old-reference', 'alias-unit')",
    )
    before = held()
    assert damaged(
        scoped_store.store,
        "DELETE FROM store_unit_aliases" if lost else "UPDATE store_unit_aliases SET unit_id = 'other-unit'",
    ) > 0

    verdict, reason = rehearsal.unit_aliases_verdict(before, held())

    assert verdict == "fail" and "lost or changed" in reason, reason


_STORED_RELATIONSHIPS = (
    "INSERT INTO store_unit_ids(id, parent_path, anchor) VALUES ('unit-1', 'Knowledge Base/Notes/Linked.md', 'one')",
    "INSERT INTO store_relationships(id, source_unit_id, relation_type, target_page_path, created_revision) "
    "VALUES ('live-1', 'unit-1', 'supports', 'Knowledge Base/Notes/Gone.md', 1)",
    "INSERT INTO store_relationships(id, source_unit_id, relation_type, target_page_path, created_revision, "
    "retired_revision) VALUES ('retired-1', 'unit-1', 'supports', 'Knowledge Base/Notes/Beta.md', 1, 2)",
)
#: The damage, and the change that the relationships row must name for it.
_RELATIONSHIP_DAMAGE = {
    "live lost": ("DELETE FROM store_relationships WHERE id = 'live-1'", "relationships lost"),
    "live wrong": (
        "UPDATE store_relationships SET relation_type = 'contradicts' WHERE id = 'live-1'", "relationships changed"
    ),
    "retired lost": ("DELETE FROM store_relationships WHERE id = 'retired-1'", "retired lost"),
    "unit ids lost": ("DELETE FROM store_unit_ids", "unit ids lost"),
    "unit ids wrong": ("UPDATE store_unit_ids SET anchor = 'two'", "unit ids changed"),
}


@pytest.mark.parametrize("name", _RELATIONSHIP_DAMAGE)
def test_the_acceptance_run_fails_a_store_that_lost_or_changed_a_stored_relationship(scoped_store, name):
    from test_store_mode_rehearsal_preflight import rehearsal

    def snapshot():
        return rehearsal_child(rehearsal._RELATIONSHIPS_CHILD, scoped_store.root)

    damaged(scoped_store.store, *_STORED_RELATIONSHIPS)
    before = snapshot()
    damage, change = _RELATIONSHIP_DAMAGE[name]
    assert damaged(scoped_store.store, damage) > 0

    verdict, reason = rehearsal.relationships_verdict({
        "relationships_before": before, "relationships_after": snapshot(), "relationship_retirements_exported": [],
    })

    assert verdict == "fail" and change in reason, reason


#: A wrong value in each table whose rows hold the files.
_FILE_WRONG = {
    "store_pages": "UPDATE store_pages SET sha256 = 'other'",
    "store_binaries": "UPDATE store_binaries SET size = size + 1",
    "store_manifest": "DELETE FROM store_manifest",
    "store_path_keys": "UPDATE store_path_keys SET path_key = path_key || '-other'",
}


@pytest.mark.parametrize("table", _FILE_WRONG)
def test_the_acceptance_run_sees_a_file_table_that_differs_from_the_files(scoped_store, table):
    from test_store_mode_rehearsal_preflight import rehearsal

    assert set(_FILE_WRONG) == set(rehearsal.FILE_TABLES)
    copy_database(scoped_store.base / "migrated.sqlite", scoped_store.store)  # the diff reads a migrated store
    assert damaged(scoped_store.store, _FILE_WRONG[table]) > 0

    checked = rehearsal_child(rehearsal._VERIFY_CHILD, scoped_store.root)

    assert list(checked["file_tables_wrong"]) == [table]


def test_the_acceptance_run_keeps_the_table_diff_of_scope_rows_without_a_class_scope(vault):
    from test_store_mode_rehearsal_preflight import rehearsal

    scoped_vault(vault, "tags: [secret]", video_block=True)

    checked = rehearsal_child(rehearsal._VERIFY_CHILD, vault)

    assert checked["class_policy"] is False and checked["scope_rows_held"]["page_scope_set"] > 0
    # The frame inherits from a page whose block the migration strips, so its queued row differs from the files'.
    assert checked["differences"] == [] and checked["explained"]["queued_inheriting_rows"] > 0
    run_the_store_passes(vault)
    verdict, reason, settled = scope_row_check(vault, checked)
    assert verdict == "pass" and "queued scope rows settled in service" in reason, reason
    assert settled["compared"] == len(checked["scope_rows_queued"])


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

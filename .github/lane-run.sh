# The pack of a deep search: its tests, the same tests on the source before the change, and its peak memory on an invented vault, before and after.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
BAD=""
part() {  # part NAME SECONDS PYTEST-ARGS
  local name=$1 limit=$2 from=$SECONDS code; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1; code=$?
  echo "== $name: exit $code after $((SECONDS - from)) s"
  grep -E "^(FAILED|ERROR) tests/" /tmp/part.txt | sed -E "s/^(FAILED|ERROR) //; s/ - .*//" > /tmp/failed.txt
  if [ -n "${EXPECT:-}" ]; then
    if [ "$code" = 1 ] && [ "$(sort -u /tmp/failed.txt)" = "$(sort -u <<< "$EXPECT")" ]; then echo "   exactly the expected failures"; code=0; fi
  fi
  [ "$code" = 0 ] || BAD="$BAD [$name]"
  grep -E "^(FAILED|ERROR|MEASURED) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-300
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-240 | awk '/^___/ {n = 0} n++ < 6' | head -60
}
# The checkout may hold one commit only, so the old source is this one with the change taken back.
OLD=$T/before; git worktree add -q --detach "$OLD" HEAD || exit 1
cat > "$T/change.patch" <<'PATCH'
diff --git a/src/evermatter/context_pack.py b/src/evermatter/context_pack.py
index a4547ef052..aea2f7b8e2 100644
--- a/src/evermatter/context_pack.py
+++ b/src/evermatter/context_pack.py
@@ -44,7 +44,6 @@ from . import (
     find_results,
     provenance,
     recall_policy,
-    recall_space,
     semantic_index,
     semantic_units,
     source_corrections,
@@ -873,7 +872,6 @@ class _Tension(NamedTuple):
     dropped: int
     embeddings_available: bool
     uncovered: int
-    matrix_loading: bool
 
 
 def _tension_pairs(
@@ -894,26 +892,22 @@ def _tension_pairs(
     embedding not yet landed, or the page moved since): they contributed no proximity
     pair this time, and the caller reports that rather than leaving it silent.
 
-    `matrix_loading` is True when a managed service's corpus matrix was still loading,
-    so no proximity pair could be read; the caller reports that too.
-
     A pair that is both authored and in band appears once, as asserted."""
     if deadline_reached():
-        return _Tension([], 0, False, 0, False)
+        return _Tension([], 0, False, 0)
     floor = corpus_aware._contradiction_floor()
     ceiling = corpus_aware._dup_threshold()
     by_canon = {corpus_aware._canon(p.rel_path): p.rel_path for p in packed_pages}
     declared = _asserted_tension(vault_root, by_canon, deadline_reached)
     if declared is None:
-        return _Tension([], 0, False, 0, False)
+        return _Tension([], 0, False, 0)
     asserted, asserted_keys = declared
     shown_asserted = asserted[:max_tension] if max_tension > 0 else asserted
-    asserted_only = _Tension(shown_asserted, len(asserted) - len(shown_asserted), False, 0, False)
+    asserted_only = _Tension(shown_asserted, len(asserted) - len(shown_asserted), False, 0)
     pair_best: dict[frozenset[str], float] = {}
     embeddings_available = False
 
     uncovered = 0
-    matrix_loading = False
     if floor < ceiling:
         # Proximity among the packed pages comes from the vectors the embedding
         # pass already published for them, never from re-encoding their bodies:
@@ -935,10 +929,7 @@ def _tension_pairs(
             chunked.append((page.rel_path, chunks))
         if deadline_reached():
             return asserted_only
-        try:
-            scores, covered = corpus_aware.pairwise_best_cosine_from_sidecar(vault_root, chunked)
-        except recall_space.CorpusMatrixCold:
-            scores, covered, matrix_loading = {}, set(), True
+        scores, covered = corpus_aware.pairwise_best_cosine_from_sidecar(vault_root, chunked, deadline_reached)
         if deadline_reached():
             return asserted_only
         embeddings_available = bool(covered)
@@ -980,7 +971,7 @@ def _tension_pairs(
     pairs = asserted + proximity
     shown = pairs[:max_tension] if max_tension > 0 else pairs
     dropped = len(pairs) - len(shown)
-    return _Tension(shown, dropped, embeddings_available, uncovered, matrix_loading)
+    return _Tension(shown, dropped, embeddings_available, uncovered)
 
 
 # ----------------------------- assembly -----------------------------
@@ -1361,7 +1352,7 @@ def assemble_pack(
             )
 
     superseded: list[dict] = []
-    measured = _Tension([], 0, False, 0, False)
+    measured = _Tension([], 0, False, 0)
     if not deadline_reached():
         with find_module._span(timings, "pack.tension"):
             superseded = _supersession_edges(
@@ -1370,10 +1361,6 @@ def assemble_pack(
             measured = _tension_pairs(vault_root, packed_pages, max_tension, deadline_reached)
     tension, t_dropped = measured.pairs, measured.dropped
     embeddings_available, uncovered = measured.embeddings_available, measured.uncovered
-    if measured.matrix_loading:
-        truncation.append(
-            "the embedding matrix is still loading; no proximity pair computed"
-        )
     if uncovered > 0:
         truncation.append(
             f"{uncovered} packed page(s) had no current embedding rows; "
diff --git a/src/evermatter/corpus_aware.py b/src/evermatter/corpus_aware.py
index deec377e75..a95319de07 100644
--- a/src/evermatter/corpus_aware.py
+++ b/src/evermatter/corpus_aware.py
@@ -33,7 +33,7 @@ import logging
 import math
 import os
 import re
-from collections.abc import Iterable
+from collections.abc import Callable, Iterable
 from dataclasses import dataclass
 from pathlib import Path
 
@@ -1110,7 +1110,7 @@ def _index_admitter(vault_root: Path):
 
 
 def pairwise_best_cosine_from_sidecar(
-    vault_root: Path, pages: Iterable[tuple[str, list[str]]]
+    vault_root: Path, pages: Iterable[tuple[str, list[str]]], expired: Callable[[], bool] = lambda: False,
 ) -> tuple[dict[frozenset[str], float], set[str]]:
     """Best cosine between each pair of `pages`, from the sidecar's own rows -- no encode.
 
@@ -1128,8 +1128,12 @@ def pairwise_best_cosine_from_sidecar(
     contributes no pairs and is absent from the returned covered set, and is
     never encoded here. Returns `({}, set())` when embeddings are disabled or
     the sidecar is unavailable, the same no-op contract as the encoding sweep.
-    In a managed runtime it raises `recall_space.CorpusMatrixCold` while the
-    corpus matrix loads in the background, and the pack reports that.
+
+    Every process reads only these pages' rows, by key. None loads the whole
+    corpus matrix for a handful of pages, and none waits for one that loads:
+    the read door's process has a memory limit that the matrix of a large vault
+    exceeds. `expired` is asked between blocks of rows; once it is true, the
+    result is `({}, set())`, because a maximum over some of the rows is wrong.
     """
     if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
         return {}, set()
@@ -1137,58 +1141,18 @@ def pairwise_best_cosine_from_sidecar(
     if not wanted:
         return {}, set()
     try:
-        import numpy as np
-
-        from . import embeddings, readiness
+        from . import embeddings
 
         # Same span as the encoding sweep on purpose (see
         # `best_cosine_per_file_for_vectors`): `texts=0` is what says it
         # encoded nothing, and `pages` how many packed pages had exact rows.
         with call_spans.span("advisory.best_cosine", {}) as measured:
-            idx = embeddings.get_embedding_index(vault_root)
-            from . import cloud_cell
-            if cloud_cell.resource_policy() == "service-v1":
-                return idx.pairwise_current_chunks(wanted)
-            # A managed service never loads a cold corpus matrix on a request's
-            # thread: a cold one starts the one background load and raises
-            # `CorpusMatrixCold` to the pack, which reports it.
-            resident = idx.require_resident_matrix() if readiness.runtime_managed() else None
-            metadata, matrix = (
-                (resident.metadata, resident.matrix) if resident is not None else idx.all_vectors()
-            )
-            # A lagging matrix still holds the old vectors of a page the sidecar
-            # has since rewritten; such a page contributes no pairs.
-            stale = resident.stale_paths if resident is not None and resident.stale_paths else ()
-            rows_by_page: dict[str, list[tuple[int, int]]] = {}
-            for row, (file_path, chunk_index) in enumerate(metadata):
-                if file_path in wanted and file_path not in stale:
-                    rows_by_page.setdefault(file_path, []).append((chunk_index, row))
-            texts = idx._texts_for(
-                [(fp, ci) for fp, rows in rows_by_page.items() for ci, _row in rows]
-            )
-            vectors: dict[str, np.ndarray] = {}
-            for file_path, rows in rows_by_page.items():
-                rows.sort()
-                chunks = wanted[file_path]
-                if [ci for ci, _row in rows] != list(range(len(chunks))):
-                    continue
-                if [texts.get((file_path, ci)) for ci, _row in rows] != chunks:
-                    continue
-                stacked = np.asarray([matrix[row] for _ci, row in rows], dtype=np.float32)
-                norms = np.linalg.norm(stacked, axis=1, keepdims=True)
-                vectors[file_path] = stacked / np.maximum(norms, 1e-12)
+            best, covered = embeddings.get_embedding_index(vault_root).pairwise_current_chunks(wanted, expired)
             if measured is not None:
                 measured["texts"] = 0
-                measured["pages"] = len(vectors)
-                measured["vectors"] = sum(len(v) for v in vectors.values())
-            best: dict[frozenset[str], float] = {}
-            names = sorted(vectors)
-            for i, a in enumerate(names):
-                for b in names[i + 1 :]:
-                    best[frozenset((a, b))] = float((vectors[a] @ vectors[b].T).max())
-            return best, set(names)
-    except recall_space.CorpusMatrixCold:
-        raise
+                measured["pages"] = len(covered)
+                measured["vectors"] = sum(len(wanted[path]) for path in covered)
+            return best, covered
     except ImportError as e:
         log.debug("pairwise_best_cosine_from_sidecar unavailable (%s)", e)
         return {}, set()
diff --git a/src/evermatter/embedding_index.py b/src/evermatter/embedding_index.py
index 97b4f3e358..01ce8866bc 100644
--- a/src/evermatter/embedding_index.py
+++ b/src/evermatter/embedding_index.py
@@ -1343,7 +1343,8 @@ class EmbeddingIndex:
     """
 
     DISK_BLOCK_ROWS = 2048
-    PAIRWISE_BLOCK_ROWS = 256
+    PAIRWISE_BLOCK_ROWS = 4096
+    PAIRWISE_STREAM_ROWS = 512
 
     def __init__(self, vault_root: Path, *, path: Path | None = None):
         self.vault_root = vault_root
@@ -3880,10 +3881,31 @@ class EmbeddingIndex:
                 conn.rollback()
                 conn.close()
 
+    @staticmethod
+    def _unit_rows(conn: sqlite3.Connection, path: str, start: int, stop: int, width: int) -> np.ndarray:
+        """The vectors of one run of a page's rows, each of length one."""
+        matrix = np.empty((stop - start, width), dtype=np.float32)
+        for row, (blob,) in enumerate(conn.execute(
+            "SELECT vector FROM chunks WHERE file_path=? AND chunk_idx>=? AND chunk_idx<? ORDER BY chunk_idx",
+            (path, start, stop),
+        )):
+            matrix[row] = np.frombuffer(blob, dtype=np.float32)
+        matrix /= np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
+        return matrix
+
     def pairwise_current_chunks(
-        self, wanted: dict[str, list[str]],
+        self, wanted: dict[str, list[str]], expired: Callable[[], bool] = lambda: False,
     ) -> tuple[dict[frozenset[str], float], set[str]]:
-        """Exact selected-parent coverage and blocked cosine maxima, no corpus cache."""
+        """The best cosine between each two of `wanted`'s pages, and the pages whose stored rows are its exact chunks.
+
+        One read transaction, by primary key, that touches only these pages' rows and keeps nothing. A page of any
+        length counts with every chunk. Pages of at most `PAIRWISE_BLOCK_ROWS` rows together are read once and compared
+        whole. Otherwise a block of that many rows of the smaller pages is held, and the larger pages pass it in runs
+        of `PAIRWISE_STREAM_ROWS`; such a score can differ from the whole product's in its last bits. The vectors and
+        one product take at most 32 MiB at 1,024 dimensions, beside the text of the wanted chunks.
+
+        `expired` is asked between blocks. Once it is true there is no result at all, as no maximum may be partial.
+        """
         if not self.path.exists():
             return {}, set()
         conn = self._connect()
@@ -3899,6 +3921,8 @@ class EmbeddingIndex:
                     "SELECT chunk_idx, chunk_text, length(vector) FROM chunks "
                     "WHERE file_path=? ORDER BY chunk_idx", (path,),
                 ):
+                    if count % self.PAIRWISE_STREAM_ROWS == 0 and expired():
+                        return {}, set()
                     if count >= len(chunks) or chunk != count or text != chunks[count] or size != width * 4:
                         exact = False
                         break
@@ -3906,28 +3930,67 @@ class EmbeddingIndex:
                 if exact and count == len(chunks) and count:
                     covered.add(path)
 
-            def blocks(path: str):
-                cursor = conn.execute(
-                    "SELECT vector FROM chunks WHERE file_path=? ORDER BY chunk_idx", (path,),
-                )
-                while rows := cursor.fetchmany(self.PAIRWISE_BLOCK_ROWS):
-                    matrix = np.empty((len(rows), width), dtype=np.float32)
-                    for n, (blob,) in enumerate(rows):
-                        matrix[n] = np.frombuffer(blob, dtype=np.float32)
-                    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
-                    matrix /= np.maximum(norms, 1e-12)
-                    yield matrix
-
             best: dict[frozenset[str], float] = {}
-            names = sorted(covered)
-            for n, a in enumerate(names):
-                for b in names[n + 1:]:
-                    maximum = -np.inf
-                    for first in blocks(a):
-                        for second in blocks(b):
-                            maximum = np.maximum(maximum, (first @ second.T).max())
-                    best[frozenset((a, b))] = float(maximum)
-            return best, covered
+
+            def compare(one: str, its: np.ndarray, other: str, others: np.ndarray) -> None:
+                if one > other:
+                    one, its, other, others = other, others, one, its
+                pair = frozenset((one, other))
+                best[pair] = float(np.maximum(best.get(pair, -np.inf), (its @ others.T).max()))
+
+            # The largest page comes last, so it only passes and is never held.
+            pages = sorted(covered, key=lambda path: (len(wanted[path]), path))
+            if len(pages) < 2:
+                return best, covered
+            if sum(len(wanted[path]) for path in pages) <= self.PAIRWISE_BLOCK_ROWS:
+                whole = [(path, self._unit_rows(conn, path, 0, len(wanted[path]), width)) for path in pages]
+                for at, (one, its) in enumerate(whole):
+                    for other, others in whole[at + 1:]:
+                        if expired():
+                            return {}, set()
+                        compare(one, its, other, others)
+                return best, covered
+
+            def runs(at: int) -> Iterator[tuple[int, int]]:
+                """A page's rows in runs, with a short rest joined to the last. The shape of a product decides the order
+                in which its sums are made, and so their last bits. A run of one row would show that most often."""
+                start, count = 0, len(wanted[pages[at]])
+                while start < count:
+                    stop = start + self.PAIRWISE_STREAM_ROWS
+                    if count - stop < max(2, self.PAIRWISE_STREAM_ROWS // 4):
+                        stop = count
+                    yield start, stop
+                    start = stop
+
+            blocks: list[list[tuple[int, int, int]]] = []
+            rows_held = self.PAIRWISE_BLOCK_ROWS
+            for at in range(len(pages) - 1):
+                for start, stop in runs(at):
+                    if not blocks or rows_held + stop - start > self.PAIRWISE_BLOCK_ROWS:
+                        blocks.append([])
+                        rows_held = 0
+                    rows_held += stop - start
+                    if blocks[-1] and blocks[-1][-1][0] == at:
+                        start = blocks[-1].pop()[1]
+                    blocks[-1].append((at, start, stop))
+
+            def passed(held: list[tuple[int, np.ndarray]], at: int, start: int, stop: int) -> None:
+                run = self._unit_rows(conn, pages[at], start, stop, width)
+                for before, rows in held:
+                    if before < at:
+                        compare(pages[before], rows, pages[at], run)
+
+            def finished(block: list[tuple[int, int, int]]) -> bool:
+                held = [(at, self._unit_rows(conn, pages[at], start, stop, width)) for at, start, stop in block]
+                for at in range(block[0][0] + 1, len(pages)):
+                    for start, stop in runs(at):
+                        if expired():
+                            return False
+                        passed(held, at, start, stop)
+                return True
+
+            # Each call lets go of its block before the next one is read.
+            return (best, covered) if all(finished(block) for block in blocks) else ({}, set())
         finally:
             conn.rollback()
             conn.close()
PATCH
(cd "$OLD" && git apply -R "$T/change.patch") || { echo "THE OLD SOURCE COULD NOT BE MADE"; exit 1; }
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks"
part "changed tests" 900 tests/test_deep_pack_reads_its_pages.py tests/test_pack_tension_from_sidecar.py tests/test_context_pack.py \
  tests/test_recall_cold_corpus_matrix.py tests/test_corpus_aware.py
cp tests/test_deep_pack_reads_its_pages.py "$OLD/tests/"
old() {  # old PART-ARGS: the same on the old source
  cd "$OLD" && export PYTHONPATH="$OLD/src:$OLD/tests:$OLD/benchmarks"
  part "$@"
  cd "$W" && export PYTHONPATH="$W/src:$W/tests:$W/benchmarks"
}
again() {  # what failed in the last part, once more on both sources, one at a time
  [ -s /tmp/failed.txt ] || return 0
  local tests kept=$BAD; mapfile -t tests < <(head -20 /tmp/failed.txt)
  part "$1, the failures alone" 400 "${tests[@]}"
  old "$1, the failures on the old source" 400 "${tests[@]}"
  BAD=$kept
}
F=tests/test_deep_pack_reads_its_pages.py:
EXPECT="$F:test_a_deep_reply_never_loads_the_vectors_of_every_page
$F:test_a_long_page_beside_a_short_one_is_read_once[A-B]
$F:test_a_long_page_beside_a_short_one_is_read_once[B-A]
$F:test_several_long_pages_are_never_read_against_themselves
$F:test_a_deadline_during_the_comparison_leaves_no_partial_maximum[8]
$F:test_a_deadline_during_the_comparison_leaves_no_partial_maximum[4096]" \
  old "new tests on the old source" 400 tests/test_deep_pack_reads_its_pages.py
part "neighbours" 1200 -n 4 --dist loadfile tests/test_find_budget.py tests/test_authored_contradictions.py tests/test_dimension_display.py \
  tests/test_waiting_page_edges.py tests/test_embedding_matrix_cache.py tests/test_embedding_cache_contract.py tests/test_passage_matrix_residency.py \
  tests/test_read_door*.py
again neighbours
part "guards" 900 -n 4 --dist loadfile $(grep -vE '^(#|$)' tests/pr_guard_modules.txt | tr '\n' ' ')
again guards
command -v node > /dev/null || { echo "NO NODE: the strict gate did not run"; BAD="$BAD [no node]"; }
if command -v node > /dev/null; then
  . infra/tool-versions.env; node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION -- > /tmp/gate.txt 2>&1; code=$?; echo "== strict gate: exit $code"; tail -5 /tmp/gate.txt | cut -c1-300
  [ "$code" = 0 ] || BAD="$BAD [strict gate]"
  "$PY" scripts/check_openspec_archive_discipline.py > /tmp/gate.txt 2>&1; code=$?; echo "== archive discipline: exit $code"; tail -3 /tmp/gate.txt | cut -c1-300
  [ "$code" = 0 ] || BAD="$BAD [archive discipline]"
fi
"$PY" -m ruff check src tests/test_deep_pack_reads_its_pages.py tests/test_pack_tension_from_sidecar.py tests/test_context_pack.py tests/test_recall_cold_corpus_matrix.py 2>&1 | tail -8
cat > "$T/test_measure.py" <<'PY'
"""Peak memory of the pack of one deep search in a store-mode vault of invented pages."""
import gc
import re
import time
from pathlib import Path

import numpy as np
import pytest
from test_activation_door_fill_wait import (
    _BACKEND, _lease_environment, coordinator_url, initialize_backend, prepare_vault)

import evermatter
from evermatter import commands, context_pack, corpus_aware, embeddings, find
from evermatter.governance.principal import library_scope

PAGES, PIECES = 4000, 25


def status(name):
    return int(re.search(name + r":\s+(\d+)", Path("/proc/self/status").read_text())[1]) / 1024


class Peak:
    def __enter__(self):
        gc.collect()
        self.before = status("VmRSS")
        Path("/proc/self/clear_refs").write_text("5")
        self.at = time.perf_counter()
        return self

    def __exit__(self, *_):
        self.ms = (time.perf_counter() - self.at) * 1000
        self.peak = status("VmHWM") - self.before
        self.kept = status("VmRSS") - self.before


@pytest.mark.timeout(1500)
def test_measure(tmp_path, monkeypatch, coordinator_url):
    for key, value in _lease_environment(tmp_path, coordinator_url).items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    token = _BACKEND.set("store")
    lines = []
    try:
        root = tmp_path / "vault"
        initialize_backend(root)
        folder = root / "Knowledge Base" / "Notes"
        folder.mkdir(parents=True, exist_ok=True)
        for at in range(PAGES):
            body = "".join(f"## Part {n}\n\n{f'Page {at} tells of the tide in part {n}. ' * 40}\n\n" for n in range(6 if at < 5 else 1))
            (folder / f"page-{at}.md").write_text(
                f"---\ntype: note\n---\n\n# Page {at}\n\nSee [[page-{(at + 1) % PAGES}]].\n\n{body}", encoding="utf-8")
        prepare_vault(root)
        index = embeddings.get_embedding_index(root)
        random = np.random.default_rng(1)
        for at in range(PAGES):
            path = f"Knowledge Base/Notes/page-{at}.md"
            page = find._CACHE.get(root / path, root) if at < 5 else None
            chunks = embeddings._chunks_for_page(root, page, allow_encode=False) if at < 5 else [f"{at} {n}" for n in range(PIECES)]
            vectors = random.standard_normal((len(chunks), embeddings.VECTOR_DIM)).astype(np.float32) * 0.013
            vectors[:, 0] = 0.93
            index.upsert_file(path, chunks, vectors, 1.0)
        index.unload_cache()
        paths = [f"Knowledge Base/Notes/page-{at}.md" for at in range(5)]
        for name in ("_neighborhood", "_tension_pairs", "_supersession_edges", "_load_parent_snapshot"):
            def counted(*args, _real=getattr(context_pack, name), _name=name, **kwargs):
                with Peak() as peak:
                    result = _real(*args, **kwargs)
                lines.append(f"   {_name}: peak {peak.peak:.1f} MiB, kept {peak.kept:.1f} MiB, {peak.ms:.0f} ms")
                return result
            monkeypatch.setattr(context_pack, name, counted)
        real = corpus_aware.pairwise_best_cosine_from_sidecar

        def reply():
            with library_scope():
                return commands.deep_engine_reply(root, {"hits": []}, paths)
        for turn in ("cold", "again"):
            with Peak() as peak:
                pack = reply()["pack"]
            lines.append(f"{turn}: peak since the last step {peak.peak:.1f} MiB, kept {peak.kept:.1f} MiB, {peak.ms:.0f} ms, "
                         f"{len(pack['contradictions']['tension'])} pairs, {len(pack['neighborhood'])} neighbours")
        pages = [(path, embeddings._chunks_for_page(root, find._CACHE.get(root / path, root), allow_encode=False)) for path in paths]
        times = []
        for _ in range(15):
            at = time.perf_counter()
            real(root, pages)
            times.append((time.perf_counter() - at) * 1000)
        lines.append(f"compare again with whatever is in memory: median {sorted(times)[7]:.1f} ms over 15, {sum(len(c) for _p, c in pages)} pieces")
        index.unload_cache()
        with Peak() as peak:
            index.all_vectors()
        lines.append(f"the whole matrix alone: peak {peak.peak:.1f} MiB")
        index.unload_cache()
        long = {f"Long {n}.md": [f"{n} {at}" for at in range(5000)] for n in range(5)}
        for path, chunks in long.items():
            index.upsert_file(path, chunks, random.standard_normal((5000, embeddings.VECTOR_DIM)).astype(np.float32), 1.0)
        index.unload_cache()
        with Peak() as peak:
            assert len(real(root, long.items())[0]) == 10
        for name in long:
            index.upsert_file(name, [], np.empty((0, embeddings.VECTOR_DIM), dtype=np.float32), 1.0)
        for pieces in (400, 3000):
            for kind, sizes in {"long page first": {"A": pieces, "B": 1}, "long page last": {"A": 1, "B": pieces},
                                "five long pages": dict.fromkeys("ABCDE", pieces)}.items():
                case = {f"{name} {kind} {pieces}.md": [f"{at}" for at in range(count)] for name, count in sizes.items()}
                for path, chunks in case.items():
                    index.upsert_file(path, chunks, random.standard_normal((len(chunks), embeddings.VECTOR_DIM)).astype(np.float32), 1.0)
                index.all_vectors()
                times = []
                for _ in range(7):
                    at = time.perf_counter()
                    assert len(real(root, case.items())[0]) == len(case) * (len(case) - 1) // 2
                    times.append((time.perf_counter() - at) * 1000)
                lines.append(f"{kind}, {pieces} pieces, matrix in memory: median {sorted(times)[3]:.1f} ms, {min(times):.1f} to {max(times):.1f}")
        lines.append(f"five pages of 5000 pieces: peak {peak.peak:.1f} MiB, {peak.ms:.0f} ms")
    finally:
        _BACKEND.reset(token)
        print("\nMEASURED source " + evermatter.__file__.replace(str(Path.home()), "~"))
        for line in lines:
            print("MEASURED " + line)
PY
cp "$T/test_measure.py" tests/test_measure_pack.py; cp "$T/test_measure.py" "$OLD/tests/test_measure_pack.py"
part "memory after" 1500 -s tests/test_measure_pack.py
old "memory before" 1500 -s tests/test_measure_pack.py
rm -f tests/test_measure_pack.py
echo "NOT AS EXPECTED IN ALL:${BAD:- nothing}"
[ -z "$BAD" ]

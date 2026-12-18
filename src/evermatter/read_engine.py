"""The read-engine seam: where the index stages of a read run.

Every reader of the resident search indexes (vector chunks, semantic units, CLIP, and the lexical statistics of
the admitted branch) reaches them through the engine that `engine_for` names for its vault. The engine computes
index results only. Admission, receipts and every decision about a returned candidate stay with the caller, who
reads the same filters and runs the same second decision on whatever an engine returns.

Engines:

- `PythonEngine` calls today's code unchanged. It is the default, and the only engine that a one-shot command
  ever resolves to.
- `RecordingEngine` is the Python engine that also writes each recordable index answer to a tape. It runs only
  when `EVERMATTER_READ_ORACLE_RECORD` names a tape file.
- `OracleEngine` answers recordable index operations from a tape at no cost in the serving process, and falls
  back to Python, counting the miss, for any operation the tape lacks. It serves drills and tests only: it
  bounds the gain that any other engine can deliver. `EVERMATTER_READ_ORACLE_REPLAY` names its tape.

Index handles (`vector_index`, `clip_index`, `page_scorer` and the dense reading) belong to the engine too, so
that an engine other than Python can hand out its own. For `PythonEngine` the handle of a vector index is the
`EmbeddingIndex` itself, so callers keep their identity and space checks unchanged.
"""

from __future__ import annotations

import atexit
import hashlib
import io
import logging
import os
import pickle
import threading
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import mode

log = logging.getLogger(__name__)

RECORD_ENV = "EVERMATTER_READ_ORACLE_RECORD"
REPLAY_ENV = "EVERMATTER_READ_ORACLE_REPLAY"


# ---------------------------------------------------------------------------------------------------------------
# Resolution


@dataclass(frozen=True, slots=True)
class Resolution:
    """The engine a vault reads through, and why that engine is not the one its setting names."""

    engine: str
    configured: str
    reason: str | None

    def as_dict(self) -> dict[str, str | None]:
        return {"engine": self.engine, "configured": self.configured, "reason": self.reason}


def resolve(vault_root: Path) -> Resolution:
    """The engine this process reads `vault_root` through.

    Only a managed serving process honours a setting other than `python`: a one-shot command always reads
    through Python, with today's results and cost (D10).
    """
    from . import readiness

    configured, reason = mode.read_engine_setting(vault_root)
    if configured == mode.DEFAULT_READ_ENGINE:
        return Resolution(configured, configured, reason)
    if not readiness.runtime_managed():
        return Resolution(mode.DEFAULT_READ_ENGINE, configured, "one_shot_process")
    if configured == "rust":
        # The core's client arrives with the native engine; until then a `rust` vault reads on Python.
        return Resolution(mode.DEFAULT_READ_ENGINE, configured, "not_installed")
    return Resolution(configured, configured, reason)


_ENGINES_LOCK = threading.Lock()
_PYTHON = None
_RECORDING: dict[str, RecordingEngine] = {}
_ORACLES: dict[str, OracleEngine] = {}


def engine_for(vault_root: Path) -> ReadEngine:
    """The engine for `vault_root`. It never raises: an unreadable setting reads as `python`."""
    global _PYTHON
    try:
        name = resolve(vault_root).engine
    except Exception:  # noqa: BLE001 - the setting must never fail a read; Python is the default engine
        name = mode.DEFAULT_READ_ENGINE
    if name == "oracle":
        tape = os.environ.get(REPLAY_ENV, "").strip()
        with _ENGINES_LOCK:
            oracle = _ORACLES.get(tape)
            if oracle is None:
                oracle = _ORACLES[tape] = OracleEngine(Tape.load(Path(tape)) if tape else Tape())
        return oracle
    record = os.environ.get(RECORD_ENV, "").strip()
    if record:
        with _ENGINES_LOCK:
            recorder = _RECORDING.get(record)
            if recorder is None:
                recorder = _RECORDING[record] = RecordingEngine(Tape.appender(Path(record)))
        return recorder
    if _PYTHON is None:
        _PYTHON = PythonEngine()
    return _PYTHON


def status(vault_root: Path) -> dict[str, Any]:
    """What a status report shows of a vault's engine: the setting, the engine in use and the reason they differ."""
    try:
        return resolve(vault_root).as_dict()
    except Exception as error:  # noqa: BLE001 - an unreadable setting is unknown, never python by silence
        return {"engine": "unknown", "configured": "unknown", "reason": type(error).__name__}


# ---------------------------------------------------------------------------------------------------------------
# The dense reading of activation's vector lane


class DenseReading:
    """One resident matrix, pinned for one activation's dense lane, with the lane's two calls and its lookups.

    A handle never changes the matrix it reads, so every later `best_of` and `best_rows` lookup reads the matrix
    that the first call scored, even when a patch lands in between (D6).
    """

    @property
    def identity(self) -> Any:
        raise NotImplementedError

    @property
    def stale(self) -> Collection[str]:
        raise NotImplementedError

    def accepts(self, query: Any) -> bool:
        raise NotImplementedError

    def bind(self, query: Any, norm: float) -> None:
        raise NotImplementedError

    def allowed_scores(self, allowed: Collection[str]) -> tuple[Any, str]:
        """`(similarities, state)`: the scores of the allowed, non-stale rows, or None when there are none."""
        raise NotImplementedError

    def ranked(self, threshold: float | None) -> dict[str, float]:
        raise NotImplementedError

    def outside(self, threshold: float | None, allowed: Collection[str]) -> list[tuple[str, float, Any]]:
        raise NotImplementedError

    def best_of(self, pages: Iterable[str]) -> Any:
        raise NotImplementedError

    def best_rows(self, pages: Iterable[str]) -> Any:
        raise NotImplementedError

    def floor(self, config: Any) -> Callable[[int], float | None]:
        raise NotImplementedError


class PythonDenseReading(DenseReading):
    """The reading over the process's own resident matrix: today's code, moved here unchanged."""

    def __init__(self, index: Any, resident: Any) -> None:
        self._index = index
        self._resident = resident
        self._unit: Any = None
        self._scores: Any = None
        self._rows: Any = None
        self._similarities: Any = None

    @property
    def identity(self) -> Any:
        return self._index.identity

    @property
    def stale(self) -> Collection[str]:
        return self._resident.stale_paths or ()

    def accepts(self, query: Any) -> bool:
        matrix = self._resident.matrix
        return bool(matrix.ndim == 2 and query.shape[0] == matrix.shape[1])

    def bind(self, query: Any, norm: float) -> None:
        self._unit = query / norm

    def _proof(self) -> Any:
        from .embedding_index import ChunkProof

        resident = self._resident
        return ChunkProof(self._index, (resident.epoch, resident.generation, resident.instance), resident.space)

    def allowed_scores(self, allowed: Collection[str]) -> tuple[Any, str]:
        import numpy as np

        resident, stale = self._resident, self.stale
        # A lagging matrix still holds the old rows of a page rewritten since; those rows answer for nothing. The hits
        # stand, but a rewritten page the caller may see went unread by meaning, so the reading is not the whole.
        state = "lane_failed" if any(path in allowed for path in stale) else "ready"
        rows = np.fromiter(
            (index for index, (path, _chunk) in enumerate(resident.metadata) if path in allowed and path not in stale),
            dtype=np.int64,
        )
        if rows.size == 0:
            return None, state
        # Score the whole matrix, then mask: indexing first copies most of the matrix on every query (#951).
        self._scores = resident.matrix @ self._unit
        self._rows = rows
        self._similarities = self._scores[rows]
        return self._similarities, state

    def ranked(self, threshold: float | None) -> dict[str, float]:
        import numpy as np

        best: dict[str, float] = {}
        if threshold is not None:
            similarities, rows = self._similarities, self._rows
            for position in np.flatnonzero(np.asarray(similarities, dtype=np.float64) >= threshold):
                path = self._resident.metadata[int(rows[position])][0]
                best[path] = max(float(similarities[position]), best.get(path, float("-inf")))
        return best

    def outside(self, threshold: float | None, allowed: Collection[str]) -> list[tuple[str, float, Any]]:
        if threshold is None:
            return []
        try:
            return self._outside_rows(threshold, allowed)
        except Exception:  # noqa: BLE001 - the lane's leads stand; the step then finds no qualifying recording
            log.warning("cited recording rows unavailable", exc_info=True)
            return []

    def _outside_rows(self, threshold: float, allowed: Collection[str]) -> list[tuple[str, float, Any]]:
        """Each fresh page outside `allowed` whose best row clears `threshold`, best first, with that row's chunk ref."""
        import numpy as np

        from .embedding_index import ChunkRef

        resident, scores, stale = self._resident, self._scores, self.stale
        proof = self._proof()
        best: dict[str, tuple[float, int]] = {}
        # The band clears few rows, so this walks the cleared rows only, never the whole matrix.
        for index in np.flatnonzero(np.asarray(scores, dtype=np.float64) >= threshold):
            path, chunk = resident.metadata[int(index)]
            if path in allowed or path in stale:
                continue
            score = float(scores[index])
            if path not in best or score > best[path][0]:
                best[path] = (score, int(chunk))
        return [
            (path, score, ChunkRef(proof, path, chunk))
            for path, (score, chunk) in sorted(best.items(), key=lambda row: (-row[1][0], row[0]))
        ]

    def best_of(self, pages: Iterable[str]) -> Any:
        from .embedding_index import PageScorer

        # The matrix is sorted by path, so the scorer finds each page's rows by bisection, never by a walk.
        return PageScorer(self._resident, frozenset()).best_scores(self._unit, pages)

    def best_rows(self, pages: Iterable[str]) -> Any:
        from .embedding_index import PageScorer

        return PageScorer(self._resident, frozenset()).best_refs(self._unit, pages, self._proof())

    def floor(self, config: Any) -> Callable[[int], float | None]:
        """The chance floor of the reading's scores for any number of choices; its median and MAD are taken once."""
        from . import chance_band

        scores = self._scores
        level: list[Callable[[int], float | None] | None] = []

        def floor(choices: int) -> float | None:
            if not level:
                level.append(chance_band.chance_level(
                    scores, alpha=float(config.working_set_semantic_alpha),
                    min_population=int(config.working_set_semantic_min_population),
                ))
            return None if level[0] is None else level[0](choices)

        return floor


@dataclass(frozen=True, slots=True)
class DenseOutcome:
    """A dense reading, or the lane state to report when there is none."""

    state: str
    reading: DenseReading | None = None


@dataclass(frozen=True, slots=True)
class RelatedBand:
    """The related-page lane's cleared rows as `(path, similarity)`, or the state that says why there are none."""

    state: str
    cleared: tuple[tuple[str, float], ...] = ()


# ---------------------------------------------------------------------------------------------------------------
# The engine interface and the Python engine


class ReadEngine:
    """The operations of the index stages. Subclasses compute them; callers decide what they may release."""

    name = "abstract"

    # -- handles
    def vector_index(self, vault_root: Path) -> Any:
        raise NotImplementedError

    def peek_vector_index(self, vault_root: Path) -> Any:
        raise NotImplementedError

    def building_index(self, vault_root: Path, path: Path) -> Any:
        raise NotImplementedError

    def clip_index(self, vault_root: Path) -> Any:
        raise NotImplementedError

    def page_scorer(self, vault_root: Path) -> Any:
        raise NotImplementedError

    # -- vector
    def select_chunks(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        raise NotImplementedError

    def search(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        raise NotImplementedError

    def best_chunks(self, index: Any, query_vec: Any, paths: Iterable[str], *, floor: str) -> Any:
        raise NotImplementedError

    def search_many(self, index: Any, query_vecs: Any, k: int, **options: Any) -> Any:
        raise NotImplementedError

    def select_passage_chunks(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        raise NotImplementedError

    def dense_reading(self, vault_root: Path, *, managed: bool) -> DenseOutcome:
        raise NotImplementedError

    def related_band(self, vault_root: Path, turn_vector: Any, *, alpha: float, min_population: int) -> RelatedBand:
        raise NotImplementedError

    def vectors(self, index: Any, *, managed: bool) -> tuple[Any, Any, Collection[str]]:
        """`(metadata, matrix, stale paths)`: the raw rows, for corpus-aware reads and audit's sweep."""
        raise NotImplementedError

    def chunk_pairs(self, index: Any, wanted: Any) -> Any:
        raise NotImplementedError

    def pairs(self, vault_root: Path, metadata: Any, matrix: Any, eligible: Any, floor: float, ceiling: float, np: Any) -> Any:
        raise NotImplementedError

    # -- units
    def search_semantic_units(self, index: Any, query_vector: Any, **options: Any) -> Any:
        raise NotImplementedError

    # -- CLIP
    def clip_search_above_chance(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        raise NotImplementedError

    def clip_paths(self, index: Any) -> list[str]:
        raise NotImplementedError

    # -- lexical, admitted branch. Each takes the Python computation as `compute`: an engine that serves the
    # operation itself ignores it, and an engine that cannot serve it calls it.
    def admitted_frequencies(self, vault_root: Path, scope: str, stems: Collection[str], compute: Callable[[], Any]) -> Any:
        raise NotImplementedError

    def admitted_rank(self, vault_root: Path, key: Mapping[str, Any], compute: Callable[[], Any]) -> Any:
        raise NotImplementedError

    def carry_statistics(self, vault_root: Path, stems: Collection[str], compute: Callable[[], Any]) -> Any:
        raise NotImplementedError


class PythonEngine(ReadEngine):
    """Today's code, unchanged."""

    name = "python"

    def vector_index(self, vault_root: Path) -> Any:
        from . import embeddings

        return embeddings.get_embedding_index(vault_root)

    def peek_vector_index(self, vault_root: Path) -> Any:
        from . import embeddings

        return embeddings.peek_embedding_index(vault_root)

    def building_index(self, vault_root: Path, path: Path) -> Any:
        from . import embeddings

        return embeddings.get_building_index(vault_root, path)

    def clip_index(self, vault_root: Path) -> Any:
        from . import embeddings

        return embeddings.get_clip_index(vault_root)

    def page_scorer(self, vault_root: Path) -> Any:
        from . import embeddings

        return embeddings.resident_page_scorer(vault_root)

    def select_chunks(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        return index.select_chunks(query_vec, k=k, **options)

    def search(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        return index.search(query_vec, k=k, **options)

    def best_chunks(self, index: Any, query_vec: Any, paths: Iterable[str], *, floor: str) -> Any:
        return index.best_chunks(query_vec, paths, floor=floor)

    def search_many(self, index: Any, query_vecs: Any, k: int, **options: Any) -> Any:
        return index.search_many(query_vecs, k, **options)

    def select_passage_chunks(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        return index.select_passage_chunks(query_vec, k, **options)

    def dense_reading(self, vault_root: Path, *, managed: bool) -> DenseOutcome:
        from . import recall_space

        # A one-shot process never loads the encoder or the matrix, so cold is expected there; a service warms them.
        cold = "lane_failed" if managed else "off"
        index = self.peek_vector_index(vault_root)
        if index is None:
            return DenseOutcome(cold)
        try:
            resident = index.require_resident_matrix() if managed else index.resident_matrix()
        except recall_space.CorpusMatrixCold:
            return DenseOutcome("lane_failed")
        if resident is None:
            # No sidecar yet, or the disk-scoring profile, which keeps no resident matrix to read.
            return DenseOutcome("off")
        return DenseOutcome("ready", PythonDenseReading(index, resident))

    def related_band(self, vault_root: Path, turn_vector: Any, *, alpha: float, min_population: int) -> RelatedBand:
        import numpy as np

        from . import chance_band, embeddings

        index = self.peek_vector_index(vault_root)
        if index is None:
            return RelatedBand("cold")
        resident = index.resident_matrix()
        if resident is None:
            return RelatedBand("cold")
        identity = index.identity
        fingerprint = embeddings.activation_fingerprint()
        query = np.asarray(turn_vector, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(query))
        if (
            identity is None
            or fingerprint is None
            or identity.fingerprint != fingerprint
            or resident.matrix.ndim != 2
            or query.shape[0] != resident.matrix.shape[1]
        ):
            return RelatedBand("space_mismatch")
        if norm == 0.0:
            return RelatedBand("unavailable")
        similarities = resident.matrix @ (query / norm)
        cleared = chance_band.semantic_band(similarities, alpha=alpha, min_population=min_population)
        if cleared is None:
            return RelatedBand("uncalibrated")
        # Only the cleared rows are mapped to pages, never the whole matrix.
        return RelatedBand(
            "ready", tuple((resident.metadata[row][0], float(similarities[row])) for row in cleared),
        )

    def vectors(self, index: Any, *, managed: bool) -> tuple[Any, Any, Collection[str]]:
        # A managed service never loads a cold corpus matrix on a request's thread: a cold one starts the one
        # background load and raises `CorpusMatrixCold` to the caller, which reports it.
        resident = index.require_resident_matrix() if managed else None
        metadata, matrix = (
            (resident.metadata, resident.matrix) if resident is not None else index.all_vectors()
        )
        # A lagging matrix still holds the old vectors of a page the sidecar has since rewritten.
        stale = resident.stale_paths if resident is not None and resident.stale_paths else ()
        return metadata, matrix, stale

    def chunk_pairs(self, index: Any, wanted: Any) -> Any:
        return index.pairwise_current_chunks(wanted)

    def pairs(self, vault_root: Path, metadata: Any, matrix: Any, eligible: Any, floor: float, ceiling: float, np: Any) -> Any:
        from . import audit

        return audit._sweep_pairs(vault_root, metadata, matrix, eligible, floor, ceiling, np)

    def search_semantic_units(self, index: Any, query_vector: Any, **options: Any) -> Any:
        return index.search_semantic_units(query_vector, **options)

    def clip_search_above_chance(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        return index.search_above_chance(query_vec, k=k, **options)

    def clip_paths(self, index: Any) -> list[str]:
        return index.all_vectors()[0]

    def admitted_frequencies(self, vault_root: Path, scope: str, stems: Collection[str], compute: Callable[[], Any]) -> Any:
        return compute()

    def admitted_rank(self, vault_root: Path, key: Mapping[str, Any], compute: Callable[[], Any]) -> Any:
        return compute()

    def carry_statistics(self, vault_root: Path, stems: Collection[str], compute: Callable[[], Any]) -> Any:
        return compute()


# ---------------------------------------------------------------------------------------------------------------
# The tape: recorded index answers, keyed by what the query asked


def _digest(*parts: Any) -> str:
    return hashlib.blake2b(repr(parts).encode("utf-8", "surrogatepass"), digest_size=12).hexdigest()


def _vector_digest(vector: Any) -> str:
    import numpy as np

    return hashlib.blake2b(np.ascontiguousarray(vector, dtype=np.float32).tobytes(), digest_size=12).hexdigest()


def _paths_digest(paths: Iterable[str] | None) -> str | None:
    return None if paths is None else _digest(sorted(paths))


_INDEX_TYPES: tuple[type, ...] = ()


def _index_types() -> tuple[type, ...]:
    global _INDEX_TYPES
    if not _INDEX_TYPES:
        from .clip_index import ClipIndex
        from .embedding_index import EmbeddingIndex

        _INDEX_TYPES = (EmbeddingIndex, ClipIndex)
    return _INDEX_TYPES


class _TapePickler(pickle.Pickler):
    """Pickles an answer without the live index its chunk references point at; replay binds the caller's own."""

    def persistent_id(self, obj: Any) -> str | None:
        return "index" if isinstance(obj, _index_types()) else None


class _TapeUnpickler(pickle.Unpickler):
    def __init__(self, file: Any, index: Any) -> None:
        super().__init__(file)
        self._index = index

    def persistent_load(self, pid: Any) -> Any:
        if pid == "index" and self._index is not None:
            return self._index
        raise pickle.UnpicklingError("a recorded answer names an index that this read does not hold")


class Tape:
    """Recorded answers by `(operation, key)`. The key names the query's own arguments and never a snapshot.

    A key that held a snapshot fingerprint, a token or a generation would miss as soon as a save landed, so a
    replay could not keep answering under write load. A key therefore names the operation and the inputs of the
    query (its vector, its terms, its depth, its floor) and ignores the allowed set and the index's token: two
    callers that ask the same query share one answer, and the second decision rejects what the replaying caller
    may not see, which the drill counts.
    """

    def __init__(self, entries: dict[tuple[str, str], bytes] | None = None, path: Path | None = None) -> None:
        self._entries = entries if entries is not None else {}
        self._path = path
        self._lock = threading.Lock()
        self._file: Any = None

    @classmethod
    def load(cls, path: Path) -> Tape:
        entries: dict[tuple[str, str], bytes] = {}
        try:
            with path.open("rb") as handle:
                while True:
                    try:
                        op, key, blob = pickle.load(handle)  # noqa: S301 - the drill's own tape, never user input
                    except EOFError:
                        break
                    except (pickle.UnpicklingError, ValueError):
                        # A tape cut short by a stopped recorder: what precedes the cut still answers.
                        break
                    entries[(op, key)] = blob
        except FileNotFoundError:
            log.warning("read-engine oracle tape %s is missing; every operation will miss", path)
        return cls(entries)

    @classmethod
    def appender(cls, path: Path) -> Tape:
        path.parent.mkdir(parents=True, exist_ok=True)
        tape = cls(path=path)
        tape._file = path.open("ab")
        atexit.register(tape.close)
        return tape

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None

    def __len__(self) -> int:
        return len(self._entries)

    def get(self, op: str, key: str, index: Any) -> Any:
        """The recorded answer, or the `MISS` sentinel."""
        blob = self._entries.get((op, key))
        if blob is None:
            return MISS
        return _TapeUnpickler(io.BytesIO(blob), index).load()

    def put(self, op: str, key: str, answer: Any) -> bool:
        """Append one answer. False when it cannot be pickled: that answer is simply not on the tape."""
        buffer = io.BytesIO()
        try:
            _TapePickler(buffer, protocol=pickle.HIGHEST_PROTOCOL).dump(answer)
        except Exception:  # noqa: BLE001 - an answer that cannot be pickled is left off the tape and counted
            return False
        blob = buffer.getvalue()
        with self._lock:
            self._entries[(op, key)] = blob
            if self._file is not None:
                pickle.dump((op, key, blob), self._file, protocol=pickle.HIGHEST_PROTOCOL)
                self._file.flush()
        return True


MISS = object()


class _TapedEngine(PythonEngine):
    """The Python engine with a tape beside each recordable index operation.

    A recordable operation is one whose arguments are plain values. `search_many` takes a caller's admission
    callable and `page_scorer` hands out a live scorer, so those two always run in Python.
    """

    def __init__(self, tape: Tape) -> None:
        self.tape = tape
        self._counts: Counter[tuple[str, str]] = Counter()
        self._counts_lock = threading.Lock()

    def count(self, op: str, outcome: str) -> None:
        with self._counts_lock:
            self._counts[(op, outcome)] += 1

    def report(self) -> dict[str, Any]:
        """Per operation: answers served from the tape, misses that fell back to Python, and answers recorded."""
        with self._counts_lock:
            counts = dict(self._counts)
        operations: dict[str, dict[str, int]] = {}
        for (op, outcome), number in sorted(counts.items()):
            operations.setdefault(op, {})[outcome] = number
        return {"engine": self.name, "tape_entries": len(self.tape), "operations": operations}

    def _serve(
        self, op: str, key: str, compute: Callable[[], Any], *, index: Any = None, outs: tuple[list | None, ...] = (),
    ) -> Any:
        raise NotImplementedError

    @staticmethod
    def _index_key(index: Any) -> str:
        return f"{type(index).__name__}:{getattr(index, 'path', '')}"

    def select_chunks(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        key = _digest(
            self._index_key(index), _vector_digest(query_vec), k, options.get("floor"),
            options.get("allowed_paths") is None,
        )
        outs = (options.get("incomplete_out"), options.get("population_out"))
        return self._serve(
            "select_chunks", key, lambda: super(_TapedEngine, self).select_chunks(index, query_vec, k, **options),
            index=index, outs=outs,
        )

    def search(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        key = _digest(
            self._index_key(index), _vector_digest(query_vec), k, options.get("floor"),
            options.get("allowed_paths") is None,
        )
        outs = (options.get("incomplete_out"), options.get("population_out"))
        return self._serve(
            "search", key, lambda: super(_TapedEngine, self).search(index, query_vec, k, **options),
            index=index, outs=outs,
        )

    def best_chunks(self, index: Any, query_vec: Any, paths: Iterable[str], *, floor: str) -> Any:
        listed = sorted(paths)
        key = _digest(self._index_key(index), _vector_digest(query_vec), floor, _paths_digest(listed))
        return self._serve(
            "best_chunks", key, lambda: super(_TapedEngine, self).best_chunks(index, query_vec, listed, floor=floor),
            index=index,
        )

    def search_semantic_units(self, index: Any, query_vector: Any, **options: Any) -> Any:
        key = _digest(
            self._index_key(index), _vector_digest(query_vector), options.get("k"),
            options.get("allowed_parent_paths") is None, options.get("allowed_unit_refs") is None,
        )
        return self._serve(
            "search_semantic_units", key,
            lambda: super(_TapedEngine, self).search_semantic_units(index, query_vector, **options),
            index=index, outs=(options.get("incomplete_out"),),
        )

    def clip_search_above_chance(self, index: Any, query_vec: Any, k: int, **options: Any) -> Any:
        key = _digest(
            self._index_key(index), _vector_digest(query_vec), k, options.get("alpha"),
            options.get("min_population"), options.get("allowed_paths") is None,
        )
        return self._serve(
            "clip_search_above_chance", key,
            lambda: super(_TapedEngine, self).clip_search_above_chance(index, query_vec, k, **options),
            index=index,
        )

    def related_band(self, vault_root: Path, turn_vector: Any, *, alpha: float, min_population: int) -> RelatedBand:
        key = _digest(str(vault_root), _vector_digest(turn_vector), alpha, min_population)
        return self._serve(
            "related_band", key,
            lambda: super(_TapedEngine, self).related_band(
                vault_root, turn_vector, alpha=alpha, min_population=min_population,
            ),
        )

    def dense_reading(self, vault_root: Path, *, managed: bool) -> DenseOutcome:
        outcome = super().dense_reading(vault_root, managed=managed)
        if outcome.reading is None:
            return outcome
        return DenseOutcome(outcome.state, _TapedReading(self, outcome.reading, str(vault_root)))

    def admitted_frequencies(self, vault_root: Path, scope: str, stems: Collection[str], compute: Callable[[], Any]) -> Any:
        key = _digest(str(vault_root), scope, tuple(stems))
        return self._serve("admitted_frequencies", key, compute)

    def admitted_rank(self, vault_root: Path, key: Mapping[str, Any], compute: Callable[[], Any]) -> Any:
        return self._serve("admitted_rank", _digest(str(vault_root), sorted(key.items(), key=lambda item: item[0])), compute)

    def carry_statistics(self, vault_root: Path, stems: Collection[str], compute: Callable[[], Any]) -> Any:
        return self._serve("carry_statistics", _digest(str(vault_root), tuple(stems)), compute)


class RecordingEngine(_TapedEngine):
    """Python serves every operation and the tape keeps each recordable answer."""

    name = "python"

    def _serve(
        self, op: str, key: str, compute: Callable[[], Any], *, index: Any = None, outs: tuple[list | None, ...] = (),
    ) -> Any:
        answer = compute()
        # Out-parameters are part of the answer: a lane reads its `incomplete_out` and `population_out` afterwards.
        recorded = self.tape.put(op, key, (answer, tuple(None if out is None else list(out) for out in outs)))
        self.count(op, "recorded" if recorded else "unrecordable")
        return answer


class OracleEngine(_TapedEngine):
    """Replays recorded answers at no cost in the serving process. For drills and tests only.

    A replayed answer still goes through the caller's normal admission and second decision. A miss falls back to
    Python and is counted, so a drill can tell how much of its load the tape served.
    """

    name = "oracle"

    def _serve(
        self, op: str, key: str, compute: Callable[[], Any], *, index: Any = None, outs: tuple[list | None, ...] = (),
    ) -> Any:
        try:
            held = self.tape.get(op, key, index)
        except Exception:  # noqa: BLE001 - an answer that cannot be restored is a miss, answered by Python
            log.debug("oracle tape answer for %s could not be restored", op, exc_info=True)
            held = MISS
        if held is MISS:
            self.count(op, "miss")
            return compute()
        answer, recorded_outs = held
        for out, items in zip(outs, recorded_outs, strict=False):
            if out is not None and items is not None:
                out.extend(items)
        self.count(op, "hit")
        return answer


class _TapedReading(DenseReading):
    """A dense reading whose scoring calls go through the tape.

    The underlying Python reading is built either way: it is a pin on a resident matrix, and its scoring is what a
    replay skips. A replay that misses scores the query as Python does.
    """

    def __init__(self, engine: _TapedEngine, real: DenseReading, vault: str) -> None:
        self._engine = engine
        self._real = real
        self._vault = vault
        self._query_key = ""
        self._allowed: Collection[str] = ()
        self._primed = False

    @property
    def identity(self) -> Any:
        return self._real.identity

    @property
    def stale(self) -> Collection[str]:
        return self._real.stale

    def accepts(self, query: Any) -> bool:
        return self._real.accepts(query)

    def bind(self, query: Any, norm: float) -> None:
        self._query_key = _vector_digest(query)
        self._real.bind(query, norm)

    def _key(self, *parts: Any) -> str:
        return _digest(self._vault, self._query_key, *parts)

    def _prime(self) -> None:
        # A replayed `allowed_scores` left the real reading unscored; a later miss needs the scores it would hold.
        if not self._primed:
            self._real.allowed_scores(self._allowed)
            self._primed = True

    def allowed_scores(self, allowed: Collection[str]) -> tuple[Any, str]:
        self._allowed = allowed

        def compute() -> tuple[Any, str]:
            self._primed = True
            return self._real.allowed_scores(allowed)

        return self._engine._serve("dense.allowed_scores", self._key(), compute)

    def ranked(self, threshold: float | None) -> dict[str, float]:
        def compute() -> dict[str, float]:
            self._prime()
            return self._real.ranked(threshold)

        return self._engine._serve("dense.ranked", self._key(), compute)

    def outside(self, threshold: float | None, allowed: Collection[str]) -> list[tuple[str, float, Any]]:
        def compute() -> list[tuple[str, float, Any]]:
            self._prime()
            return self._real.outside(threshold, allowed)

        return self._engine._serve("dense.outside", self._key(), compute, index=self._index())

    def _index(self) -> Any:
        return getattr(self._real, "_index", None)

    def best_of(self, pages: Iterable[str]) -> Any:
        listed = sorted(pages)
        return self._engine._serve(
            "dense.best_of", self._key(_paths_digest(listed)), lambda: self._real.best_of(listed),
        )

    def best_rows(self, pages: Iterable[str]) -> Any:
        listed = sorted(pages)
        return self._engine._serve(
            "dense.best_rows", self._key(_paths_digest(listed)), lambda: self._real.best_rows(listed),
            index=self._index(),
        )

    def floor(self, config: Any) -> Callable[[int], float | None]:
        real: list[Callable[[int], float | None]] = []

        def level(choices: int) -> float | None:
            def compute() -> float | None:
                if not real:
                    self._prime()
                    real.append(self._real.floor(config))
                return real[0](choices)

            return self._engine._serve("dense.floor", self._key(choices), compute)

        return level


def report() -> dict[str, Any]:
    """The tape counts of every taped engine in this process, for a drill's report."""
    with _ENGINES_LOCK:
        engines = [*_RECORDING.values(), *_ORACLES.values()]
    return {"engines": [engine.report() for engine in engines]}


def reset_for_tests() -> None:
    """Drop the engine singletons and their tapes. Tests that set the oracle's environment call it."""
    global _PYTHON
    with _ENGINES_LOCK:
        for recorder in _RECORDING.values():
            recorder.tape.close()
        _RECORDING.clear()
        _ORACLES.clear()
        _PYTHON = None
    mode._READ_ENGINE_MEMO = None


__all__ = [
    "DenseOutcome", "DenseReading", "OracleEngine", "PythonEngine", "ReadEngine", "RecordingEngine", "RelatedBand",
    "Resolution", "Tape", "engine_for", "report", "resolve", "status",
]

# The pack of a deep search: its tests, the same tests on the source before the change, and its peak memory on an invented vault, before and after.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
BAD=""
part() {  # part NAME SECONDS PYTEST-ARGS
  local name=$1 limit=$2 from=$SECONDS code; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1; code=$?
  echo "== $name: exit $code after $((SECONDS - from)) s"
  [ "$code" = 0 ] || BAD="$BAD [$name]"
  grep -E "^(FAILED|ERROR|MEASURED) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-300
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-240 | awk '/^___/ {n = 0} n++ < 6' | head -60
}
OLD=$T/before; git worktree add -q --detach "$OLD" HEAD^ || exit 1
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks"
part "changed tests" 900 tests/test_deep_pack_reads_its_pages.py tests/test_pack_tension_from_sidecar.py tests/test_context_pack.py \
  tests/test_recall_cold_corpus_matrix.py tests/test_corpus_aware.py
cp tests/test_deep_pack_reads_its_pages.py "$OLD/tests/"
(cd "$OLD" && export PYTHONPATH="$OLD/src:$OLD/tests" && echo "BEFORE THE CHANGE, one failure is expected" && part "new tests on the old source" 400 tests/test_deep_pack_reads_its_pages.py)
part "neighbours" 1200 -n 4 --dist loadfile tests/test_find_budget.py tests/test_authored_contradictions.py tests/test_dimension_display.py \
  tests/test_waiting_page_edges.py tests/test_embedding_matrix_cache.py tests/test_embedding_cache_contract.py tests/test_passage_matrix_residency.py \
  tests/test_read_door*.py
part "guards" 900 -n 4 --dist loadfile $(grep -vE '^(#|$)' tests/pr_guard_modules.txt | tr '\n' ' ')
if command -v node > /dev/null; then
  . infra/tool-versions.env; node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION -- 2>&1 | tail -3
  "$PY" scripts/check_openspec_archive_discipline.py 2>&1 | tail -3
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
        lines.append(f"five pages of 5000 pieces: peak {peak.peak:.1f} MiB, {peak.ms:.0f} ms")
    finally:
        _BACKEND.reset(token)
        print("\nMEASURED source " + evermatter.__file__.replace(str(Path.home()), "~"))
        for line in lines:
            print("MEASURED " + line)
PY
cp "$T/test_measure.py" tests/test_measure_pack.py; cp "$T/test_measure.py" "$OLD/tests/test_measure_pack.py"
part "memory after" 1500 -s tests/test_measure_pack.py
(cd "$OLD" && export PYTHONPATH="$OLD/src:$OLD/tests" && part "memory before" 1500 -s tests/test_measure_pack.py)
rm -f tests/test_measure_pack.py
echo "NOT AS EXPECTED IN ALL:${BAD:- nothing}"
[ -z "$BAD" ]

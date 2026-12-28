set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
export PYTHONPATH="$W/src:$W/tests"
echo "== 0. it compiles"
if ! cargo check --locked --manifest-path $M --all-targets > "$T/check.txt" 2>&1; then
  grep -E -A14 "^error" "$T/check.txt" | cut -c1-240 | head -400
  echo "STOP: does not compile"; exit 3
fi
grep -E -A9 "^warning" "$T/check.txt" | cut -c1-200 | head -60
tests() {  # NAME SECONDS ARGS: the counts, each red test by name, and what it said
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfEs --tb=short "$@" > "$T/$name.txt" 2>&1; echo "exit $?"
  grep -E "^[0-9]+ (passed|failed|skipped)|^(FAILED|ERROR|SKIPPED) " "$T/$name.txt" | cut -c1-260
  grep -E "^(E  |_____)" "$T/$name.txt" | cut -c1-1500 | head -200
}
engine() {
  cargo build --release --locked --manifest-path $M 2>&1 | tail -1
  export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
  [ -x "$EVERMATTER_READ_ENGINE_BINARY" ] || { echo "STOP: no engine"; exit 3; }
}
planted() {  # FILE SED-EXPRESSION TEST...: one mistake in the engine, which must turn the test red
  local file=$1 change=$2; shift 2
  cp "$file" "$T/before.rs"
  sed -i "$change" "$file"
  if cmp -s "$file" "$T/before.rs"; then echo "NOT PLANTED: $change"; return; fi
  if cargo build --release --locked --manifest-path $M > "$T/planted.txt" 2>&1; then
    timeout 900 "$PY" -m pytest -q --tb=line -p conftest "$@" > "$T/planted.txt" 2>&1; echo "planted '$change': exit $? (1 is a red test, as it must be)"
    grep -E "^[0-9]+ (passed|failed|skipped)|^FAILED" "$T/planted.txt" | cut -c1-200
  else echo "PLANTED DOES NOT COMPILE: $change"; grep -E -A6 "^error" "$T/planted.txt" | head -20; fi
  cp "$T/before.rs" "$file"
}
board() {  # the scoreboard, of the named cases or whole
  PYTHONPATH="$W/src:$W/benchmarks" timeout 1800 "$PY" -m read_conformance --out "$T/board" "$@" 2>&1 | cut -c1-1800 | tail -90
}
planted_unit() {  # FILE SED-EXPRESSION TEST: the same for a test of the engine's own
  local file=$1 change=$2 name=$3
  cp "$file" "$T/before.rs"
  sed -i "$change" "$file"
  if cmp -s "$file" "$T/before.rs"; then echo "NOT PLANTED: $change"; return; fi
  cargo test --locked --manifest-path $M --bins "$name" > "$T/planted.txt" 2>&1; echo "planted '$change': exit $? (101 is a red test, as it must be)"
  grep -E "^test result|^test .*FAILED|^error" "$T/planted.txt" | cut -c1-200 | head -8
  cp "$T/before.rs" "$file"
}
echo "== 1. the engine's own tests and its lint"
cargo test --locked --manifest-path $M --bins > "$T/bins.txt" 2>&1; echo "bins exit $?"
grep -E "^test result|^test .*FAILED|panicked|^error" "$T/bins.txt" | head -40; grep -A6 "panicked" "$T/bins.txt" | cut -c1-300 | head -80
bash native/lint.sh > "$T/lint.txt" 2>&1; echo "lint exit $?"; grep -E -A9 "^(error|warning)" "$T/lint.txt" | head -120
engine
echo "== 2. searches against Python"
tests t1 3300 -p conftest native/test_search_hunt.py native/test_search_parity.py native/test_search_paging_parity.py
echo "== 3. the door, and what the worker sends"
tests t2 1500 tests/test_read_door_search.py tests/test_read_engine_*.py tests/test_empty_query_category_recall.py tests/test_user_notes.py
tests t3 1500 -p conftest native/test_read_door_search.py
echo "== 4. the scoreboard"
board --compare benchmarks/read_conformance/baseline.json
echo "== 5. planted mistakes"
S=native/read-engine/src/search
R=native/read-engine/src/resident
P=native/test_search_paging_parity.py
planted_unit $S/filters.rs 's/self.named \* EACH/0 * self.named/' the_names_of_categories_and_kinds
planted_unit $S/expression.rs 's/super::filters::VALUES)/super::filters::VALUES * 2)/' any_other_expression_is_left_to_python
planted_unit $R/matrix.rs 's/\["semantic_unit_generation", /["generation", /' a_unit_keeps_its_exact_score
planted_unit $R/matrix.rs 's/last\.filter(alike)/last/' a_unit_keeps_its_exact_score
planted_unit $R/mod.rs 's/over > 0 \&\& over <= spare/over > 0/' the_vectors_of_the_units_make_room
planted_unit $R/matrix.rs 's/"SELECT count(\*) FROM chunks"/"SELECT count(*), 0 FROM chunks"/' a_load_goes_on
planted $S/mod.rs 's/let spare = search.release_gate.unwrap_or(0);/let spare = 0;/' $P::test_every_page_of_a_search_has_pythons_bytes $P::test_the_deepest_page_is_a_hundred_hits
planted $S/mod.rs 's/unfiled::listed(left, asked.limit as usize)/unfiled::notice(left)/' $P::test_a_list_names_the_categories_near_it_and_adds_the_tied_ones_as_python_does $P::test_every_page_of_a_list_of_units_has_pythons_bytes
planted $S/unit_rank.rs 's/is_some_and(|held| moved(held, path, &reading.own, anchor))/is_some_and(|_| false)/' $P::test_the_numbers_of_the_categories_are_pythons
planted $S/category_counts.rs 's/place < limits.most_used/place < 0/' $P::test_a_list_names_the_categories_near_it_and_adds_the_tied_ones_as_python_does
planted $S/category_counts.rs 's/ \&\& Some(&kept.state) == state.as_ref()//' $P::test_the_numbers_of_the_categories_are_pythons
echo "== 6. the vectors"
uv sync --frozen --extra embeddings-onnx -q
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2>/dev/null
uv pip install -q --python "$PY" onnx --constraints "$T/locked.txt"
engine
tests t4 1800 -p conftest native/test_vector_search_parity.py
V=native/test_vector_search_parity.py::test_the_statements_of_a_category_rank_by_vectors_as_python_does
planted $S/unit_rank.rs 's/self.scores\[first + at\]/self.scores[at]/' $V
planted $S/unit_rank.rs 's/if same && text.proven/if text.proven/' $V
planted $S/unit_rank.rs 's/rank::borrowed(weights\[2\], at, config)/0.0/' $V
echo "== 7. times"
engine
uv sync --frozen --extra embeddings-onnx -q
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2>/dev/null
uv pip install -q --python "$PY" onnx --constraints "$T/locked.txt"
cat > native/test_short_lists_timing.py <<'PYTHON'
"""A measurement for one run: what a search of statements costs in an invented vault with tens of thousands of them."""
import asyncio
import collections
import json
import os
import random
import re
import sqlite3
import statistics
import sys
import time
from contextlib import closing, suppress
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

import test_vector_search_parity as vector_parity  # noqa: E402
from test_read_page_parity import save  # noqa: E402
from test_recall_parity import seed as write_pages  # noqa: E402
from test_search_paging_parity import (  # noqa: E402, F401
    built_engine, coordinator_url, current, engine, release, runtime_dir, service, vault_root,
)
from test_search_parity import engine_search, public_call, python_search, serving, settled  # noqa: E402

from evermatter import deferred_index, read_engine_client, readiness  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402

pytestmark = pytest.mark.timeout(6600)
WORDS = vector_parity.WORDS
LABELS = ("fact", "fact", "fact", "decision", "signal", "finding, claim", "quay rule", "wharf rule, claim", "tide", "anchor")
PAGES, LINES = int(os.environ["PAGES"]), 10


def drawn(rng: random.Random) -> dict[str, str]:
    def page(at: int) -> str:
        lines = "".join(f"- [{LABELS[line % len(LABELS)]}] {' '.join(rng.choices(WORDS, k=9))} {at} {line}\n" for line in range(LINES))
        lines += f"- [rare rule] {' '.join(rng.sample(WORDS, 8))} zephyr\n" if at <= 2 else ""
        return (f"---\ntype: insight\nexomem_id: 00000000-0000-4000-8000-{at:012d}\ntitle: Tally {at}\n"
                f"updated: 2025-{at % 12 + 1:02d}-{at % 28 + 1:02d}\n---\n\n# Tally {at}\n\nA tally.\n\n{lines}")
    return {f"Knowledge Base/Notes/Insights/Tally {at}.md": page(at) for at in range(1, PAGES + 1)}


async def taken_in(root: Path) -> None:
    """Wait until no save of the service waits to be shown: the engine hands every search back until then."""
    deferred_index._connect(root, create=True).close()
    states = None
    for _ in range(1200):
        with closing(sqlite3.connect(f"file:{deferred_index.store_path(root)}?mode=ro", uri=True)) as store:
            states = store.execute("SELECT state, count(*) FROM pending_recall_rows GROUP BY state").fetchall()
        if all(state == "retired" for state, _ in states):
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"a save still waits: {states}")


async def derived(root: Path) -> None:
    for _ in range(1200):
        with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
            [left] = store.execute("SELECT count(*) FROM store_derivation_queue WHERE path LIKE '%/Tally %'").fetchone()
        if not left:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"{left} pages wait")


async def patient(name: str, step) -> None:
    for tries in range(40):
        try:
            return await step()
        except AssertionError:
            print(f"still {name} after {tries + 1} waits", flush=True)
    raise AssertionError(name)


def cold(root: Path) -> None:
    """Put the store's files out of the machine's file cache, as after a start."""
    for file in connection.store_path(root).parent.rglob("*"):
        with suppress(FileNotFoundError):  # a log can go away meanwhile
            if file.is_file():
                handle = os.open(file, os.O_RDONLY)
                os.fsync(handle)
                os.posix_fadvise(handle, 0, 0, os.POSIX_FADV_DONTNEED)
                os.close(handle)


def shapes(rng: random.Random):
    """A name, whether every round asks the same, and what it asks."""
    def words() -> str:
        return " ".join(rng.sample(WORDS, 2))
    rare = {"categories": ["rare rule"]}
    yield "words among all statements", False, lambda: {"query": words(), "limit": 10, "options": {"result_level": "unit"}}
    yield "words in a category of two", False, lambda: {"query": words(), "limit": 10, "options": rare}
    yield "literal words in a category of two", True, lambda: {"query": "zephyr", "limit": 10, "options": {**rare, "mode": "keyword"}}
    yield "a list of a category of two", True, lambda: {"limit": 10, "options": rare}
    yield "the numbers of the categories", True, lambda: {"options": {"list_categories": True}}


def said(times: list[float]) -> str:
    return f"{statistics.median(times):.0f} (most {max(times):.0f})" if times else "none"


def told(process, socket_path) -> str:
    """What the engine keeps, and the memory of its process."""
    reply = read_engine_client.probe(socket_path, 20)
    memory = re.findall(r"(VmHWM|VmRSS):\s+(\d+)", Path(f"/proc/{process.pid}/status").read_text())
    kept = {name: (slot["state"], slot["bytes"] >> 20, slot["loaded_ms"]) for name, slot in reply["resident"].items()}
    return f"{kept} MiB and ms to load; process {[(name, int(size) >> 10) for name, size in memory]} MiB"


@pytest.mark.parametrize("engine", [2 << 30], indirect=True)
def test_the_time_of_a_search_of_statements(service, engine, monkeypatch, tmp_path):  # noqa: F811
    rng = random.Random(77)
    process, socket_path = engine
    # The scan of all statements costs by the width of a vector, so it is that of a real encoder.
    monkeypatch.setattr(vector_parity, "WIDTH", 1024)
    vector_parity.install_encoder(tmp_path / "model", monkeypatch)
    readiness.reset()

    async def by_engine(args: dict):
        started = time.perf_counter()
        served = await asyncio.to_thread(engine_search, service.engine, service.root, args)
        return served, 1000 * (time.perf_counter() - started)

    async def by_python(client, args: dict):
        started = time.perf_counter()
        oracle = await python_search(client, args)
        return oracle, 1000 * (time.perf_counter() - started)

    async def first(args: dict) -> str:
        """How long a search waits for what the engine loads, and what each try before that was told."""
        started, tries = time.perf_counter(), []
        for _ in range(600):
            served, took = await by_engine(args)
            if served.reason != "warming":
                return f"{served.reason or served.status} after {1000 * (time.perf_counter() - started):.0f} ms, this try {took:.0f} ms; before it 'warming' in {[round(one) for one in tries]} ms"
            tries.append(took)
            await asyncio.sleep(0.1)
        return "never ready"

    async def scenario():
        async with serving() as client:
            async def ready() -> None:
                await patient("deriving", lambda: derived(service.root))
                await patient("settling", lambda: settled(service.root, list(texts)[-1:], files=False))
                await patient("embedding", lambda: vector_parity.embedded(service.root))
                await current(service.root)
                await taken_in(service.root)

            began = time.perf_counter()
            await client.call_tool(*public_call(*vector_parity.PAGES[0]))
            await taken_in(service.root)
            texts = drawn(rng)
            pages = list(texts.items())
            for start in range(0, len(pages), 250):
                await asyncio.to_thread(write_pages, service.root, dict(pages[start:start + 250]))
            await ready()
            print(f"NOTE {PAGES} pages with {PAGES * LINES} statements, ready after {time.perf_counter() - began:.0f} s", flush=True)
            sizes = {file.name: file.stat().st_size >> 20 for file in connection.store_path(service.root).parent.rglob("*") if file.stat().st_size >> 20}
            print(f"NOTE files in MiB {sizes}", flush=True)

            page, unit = {"query": "kelp tide"}, {"query": "kelp tide", "options": {"result_level": "unit"}}
            await by_python(client, page)
            print(f"FIRST page search of the engine: {await first(page)}", flush=True)
            await asyncio.to_thread(cold, service.root)
            print(f"FIRST statement search of the engine, cold files: {await first(unit)}", flush=True)
            await asyncio.to_thread(cold, service.root)
            _, took = await by_python(client, unit)
            print(f"FIRST statement search of Python, cold files: {took:.0f} ms", flush=True)
            print(f"NOTE the engine keeps {await asyncio.to_thread(told, process, socket_path)}", flush=True)

            for name, equal, shape in shapes(rng):
                python, whole, inside, differ, reasons = [], [], [], 0, collections.Counter()
                args = shape()
                await asyncio.to_thread(cold, service.root)
                served, icy = await by_engine(args)
                icy = f"{icy:.0f} ({served.reason or served.status})"
                _, earlier = await by_python(client, args)
                for _ in range(8):
                    args = args if equal else shape()
                    served, took = await by_engine(args)
                    oracle, waited = await by_python(client, args)
                    reasons[served.reason or served.status] += 1
                    whole.append(took)
                    python.append(waited)
                    if served.status == "served":
                        inside.append(served.timings["wall_ms"])
                        differ += json.dumps(served.reply) != json.dumps(oracle) if equal else [
                            hit.get("unit_ref") for hit in served.reply.get("hits", ())] != [hit.get("unit_ref") for hit in oracle.get("hits", ())]
                    if sum(python) > 60_000 and len(python) >= 3:
                        break
                print(f"TIME {name}: engine {said(inside)} ms, with its frame {said(whole)} ms, once with cold files {icy} ms; Python {said(python)} ms, "
                      f"its first {earlier:.0f} ms; {dict(reasons)}, other answers {differ}", flush=True)

            wanted = [one for one in shapes(rng) if one[0].startswith(("literal", "the numbers"))]
            for name, _, shape in wanted:
                for side, ask in (("engine", by_engine), ("Python", lambda args: by_python(client, args))):
                    alone, two, reasons = [], [], collections.Counter()
                    for _ in range(4):
                        _, took = await ask(shape())
                        alone.append(took)
                        started = time.perf_counter()
                        pair = await asyncio.gather(ask(shape()), ask(shape()))
                        two.append(1000 * (time.perf_counter() - started))
                        reasons.update(getattr(reply, "reason", None) or "served" for reply, _ in pair)
                    print(f"TWO {name}: {side} alone {said(alone)} ms, two callers at once both done in {said(two)} ms; {dict(reasons)}", flush=True)

            changed, body = pages[1]
            turn = 0
            for name, equal, shape in shapes(rng):
                if not equal:
                    continue
                args, times = shape(), {side: ([], []) for side in ("engine", "Python")}
                for _ in range(4):
                    turn += 1
                    await asyncio.to_thread(save, service.root, changed, body + f"\n- [signal] A new line of kelp {turn}\n")
                    await ready()
                    for side, ask in (("engine", by_engine), ("Python", lambda args: by_python(client, args))):
                        for kept in times[side]:
                            reply, took = await ask(args)
                            assert getattr(reply, "reason", None) is None, reply.reason
                            kept.append(took)
                told_times = "; ".join(f"{side} first {said(first)} ms, then {said(then)} ms" for side, (first, then) in times.items())
                print(f"AFTER a save, {name}: {told_times}", flush=True)
            print(f"NOTE the engine keeps {await asyncio.to_thread(told, process, socket_path)}", flush=True)

    asyncio.run(scenario())
PYTHON
for pages in 3000 10000; do
  echo "== $pages pages"
  PAGES=$pages timeout 5400 "$PY" -m pytest -q -s --tb=short -p conftest native/test_short_lists_timing.py 2>&1 | grep -E "^\.?(TIME|FIRST|TWO|AFTER|NOTE|PLAN|still|E  )|passed|failed" | cut -c1-900
  free -m | head -2
done

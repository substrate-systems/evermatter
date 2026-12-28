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
engine
echo "== 1. a vault of many invented units"
cat > native/test_many_units_timing.py <<'PYTHON'
"""A measurement for one run: what a search of units costs in an invented vault with tens of thousands of them."""
import asyncio
import collections
import os
import random
import sqlite3
import statistics
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

import test_vector_search_parity as vector_parity  # noqa: E402
from test_recall_parity import seed as write_pages  # noqa: E402
from test_search_paging_parity import (  # noqa: E402, F401
    built_engine, coordinator_url, current, engine, release, runtime_dir, service, vault_root,
)
from test_search_parity import engine_search, public_call, python_search, serving, settled  # noqa: E402

from evermatter import deferred_index, readiness  # noqa: E402

pytestmark = pytest.mark.timeout(3300)
WORDS = vector_parity.WORDS
LABELS = ("fact", "fact", "fact", "decision", "signal", "finding", "quay rule", "wharf rule", "tide", "anchor")
PAGES, LINES = 3000, 10


def drawn(rng: random.Random) -> dict[str, str]:
    def page(at: int) -> str:
        lines = "".join(f"- [{LABELS[line % len(LABELS)]}] {' '.join(rng.choices(WORDS, k=9))} {at} {line}\n" for line in range(LINES))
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
            parts = store.execute("SELECT component, state, count(*) FROM derived_batch_components GROUP BY 1, 2").fetchall()
        if all(state == "retired" for state, _ in states):
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"a save still waits: {states}, {parts}")


async def waited(root: Path, paths: list[str]) -> None:
    for tries in range(15):
        try:
            return await settled(root, paths, files=False)
        except AssertionError:
            print(f"still deriving after {tries + 1} waits", flush=True)
    raise AssertionError("the derivation did not finish")


def shapes(rng: random.Random):
    def words() -> str:
        return " ".join(rng.sample(WORDS, 2))
    yield "words in a kind of 30,000", lambda: {"query": words(), "limit": 10, "options": {"kinds": ["observation"]}}
    yield "words in a category of 9,000", lambda: {"query": words(), "limit": 10, "options": {"categories": ["fact"]}}
    yield "words in a category of 3,000", lambda: {"query": words(), "limit": 10, "options": {"categories": ["tide"]}}
    yield "words among all units", lambda: {"query": words(), "limit": 10, "options": {"result_level": "unit"}}
    yield "a list of a kind of 30,000", lambda: {"limit": rng.randint(5, 20), "options": {"kinds": ["observation"]}}
    yield "a list of a category of 3,000", lambda: {"limit": rng.randint(5, 20), "options": {"categories": ["tide"]}}
    yield "an empty list and its near ones", lambda: {"limit": rng.randint(5, 20), "options": {"categories": ["tides rule"]}}
    yield "the numbers of the categories", lambda: {"options": {"list_categories": True}}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_time_of_a_search_of_units(service, monkeypatch, tmp_path):  # noqa: F811
    rng = random.Random(77)
    vectors = "VECTORS" in os.environ
    if vectors:
        # The scan of all units costs by the width of a vector, so it is that of a real encoder.
        monkeypatch.setattr(vector_parity, "WIDTH", 1024)
        vector_parity.install_encoder(tmp_path / "model", monkeypatch)
    readiness.reset()

    async def scenario():
        async with serving() as client:
            await client.call_tool(*public_call(*vector_parity.PAGES[0]))
            await taken_in(service.root)
            texts = list(drawn(rng).items())
            for start in range(0, len(texts), 250):
                await asyncio.to_thread(write_pages, service.root, dict(texts[start:start + 250]))
            await waited(service.root, [path for path, _ in texts])
            if vectors:
                for tries in range(20):
                    try:
                        await vector_parity.embedded(service.root)
                        break
                    except AssertionError:
                        print(f"still embedding after {tries + 1} waits", flush=True)
                await vector_parity.warmed(client, service.engine, service.root)
            await current(service.root)
            await taken_in(service.root)
            probe = await asyncio.to_thread(engine_search, service.engine, service.root, {"options": {"categories": ["tide"]}})
            assert probe.status == "served", probe.reason
            for name, shape in shapes(rng):
                python, whole, inside, differ, reasons = [], [], [], 0, collections.Counter()
                for at in range(9):
                    args = shape()
                    started = time.perf_counter()
                    served = await asyncio.to_thread(engine_search, service.engine, service.root, args)
                    between = time.perf_counter()
                    oracle = await python_search(client, args)
                    ended = time.perf_counter()
                    reasons[served.reason or served.status] += 1
                    if served.status == "served":
                        differ += [hit.get("unit_ref") for hit in served.reply.get("hits", ())] != [
                            hit.get("unit_ref") for hit in oracle.get("hits", ())]
                        inside.append(served.timings["wall_ms"])
                    if at:  # the first one fills the caches of both sides
                        whole.append(1000 * (between - started))
                        python.append(1000 * (ended - between))
                middle = lambda times: f"{statistics.median(times):.0f} (most {max(times):.0f})" if times else "none"  # noqa: E731
                print(f"TIME {name}: engine {middle(inside[1:])} ms, first {inside[0] if inside else 0:.0f} ms, with its frame "
                      f"{middle(whole)} ms, Python {middle(python)} ms; {dict(reasons)}, other hits in {differ}", flush=True)

    asyncio.run(scenario())
PYTHON
timeout 2700 "$PY" -m pytest -q -s --tb=short -p conftest native/test_many_units_timing.py 2>&1 | grep -E "^(TIME|still|E  )|passed|failed|TIME" | cut -c1-600
echo "== 2. the same where vectors rank"
uv sync --frozen --extra embeddings-onnx -q
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2>/dev/null
uv pip install -q --python "$PY" onnx --constraints "$T/locked.txt"
VECTORS=1 timeout 3300 "$PY" -m pytest -q -s --tb=short -p conftest native/test_many_units_timing.py 2>&1 | grep -E "^(TIME|still|E  )|passed|failed|TIME" | cut -c1-600

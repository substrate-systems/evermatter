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
echo "== 5. planted mistakes"
S=native/read-engine/src/search
R=native/read-engine/src/resident
planted_unit $R/matrix.rs 's/last\.filter(alike)/last/' a_unit_keeps_its_exact_score
echo "== 7. times"
engine
uv sync --frozen --extra embeddings-onnx -q
uv export --frozen --extra embeddings --no-hashes --no-emit-project > "$T/locked.txt" 2>/dev/null
uv pip install -q --python "$PY" onnx --constraints "$T/locked.txt"
cat > native/test_short_lists_timing.py <<'PYTHON'
"""A measurement for one run: what a search of statements costs in an invented vault with tens of thousands of them."""
import asyncio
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
from test_recall_parity import seed as write_pages  # noqa: E402
from test_search_paging_parity import (  # noqa: E402, F401
    built_engine, coordinator_url, current, engine, release, runtime_dir, service, vault_root,
)
from test_search_parity import engine_search, public_call, python_search, serving, settled  # noqa: E402

from evermatter import category_counts, deferred_index, read_engine_client, readiness  # noqa: E402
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

            await by_python(client, {"query": "kelp tide"})
            for _ in range(240):
                served, _ = await by_engine({"options": {"list_categories": True}})
                if served.status == "served":
                    break
                await asyncio.sleep(0.5)
            for name, equal, shape in shapes(rng):
                if name not in ("a list of a category of two", "the numbers of the categories"):
                    continue
                args = shape()
                await by_python(client, args)
                for seconds in (0.2, category_counts.COUNT_SECONDS, 60.0):
                    with monkeypatch.context() as patched:
                        patched.setattr(category_counts, "COUNT_SECONDS", seconds)
                        for _ in range(4):
                            served, took = await by_engine(args)
                            assert served.status == "served", served.reason
                            oracle, waited = await by_python(client, args)
                            same = json.dumps(served.reply) == json.dumps(oracle)
                            print(f"TIME {name}, Python may count for {seconds} s: engine {took:.0f} ms, Python {waited:.0f} ms, same answer: {same}", flush=True)
                            if not same:
                                for side, reply in (("engine", served.reply), ("Python", oracle)):
                                    names = [key for key in reply if json.dumps(reply[key]) != json.dumps((oracle if side == "engine" else served.reply).get(key))]
                                    print(f"NOTE {side} differs in {names}: {json.dumps({key: reply[key] for key in names if key != 'categories_in_use'})[:500]}", flush=True)

    asyncio.run(scenario())
PYTHON
for pages in 10000; do
  echo "== $pages pages"
  PAGES=$pages timeout 5400 "$PY" -m pytest -q -s --tb=short -p conftest native/test_short_lists_timing.py 2>&1 | grep -E "^\.?(TIME|FIRST|TWO|AFTER|NOTE|PLAN|still|E  )|passed|failed" | cut -c1-900
  free -m | head -2
done

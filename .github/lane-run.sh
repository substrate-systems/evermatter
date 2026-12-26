set -uo pipefail

cd "$W"
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_DISABLE_EMBEDDINGS=1
repair=src/evermatter/vault_store/vectors.py
case_id=tests/test_vault_store_embeddings.py::test_a_drain_can_finish_the_walk_while_another_checks_for_owed_pages
errors=0
run() {
    "$@" || errors=$((errors + 1))
}

git show "HEAD^:$repair" > "$T/before.py" || exit 1
cp "$repair" "$T/after.py" || exit 1
cp "$T/before.py" "$repair" || exit 1
echo '=== Vector cursor regression on the parent source ==='
python -m pytest -q "$case_id" 2>&1 | tee "$T/vector-red.log"
cp "$T/after.py" "$repair" || exit 1
run grep -E '^([=]+ )?1 failed ' "$T/vector-red.log"
run grep -E 'TypeError: can only concatenate str .*NoneType' "$T/vector-red.log"
echo '=== Vector cursor regression on the repaired source ==='
run python -m pytest -q "$case_id"

echo '=== Door, judge and access ==='
run python -m pytest -q tests/test_read_door_serve.py tests/test_read_door_shadow.py tests/test_read_door_lookups.py
run python -m pytest -q tests/test_read_door_end.py -k 'review_freshness'

echo '=== Rust read engine ==='
export CARGO_TARGET_DIR="$T/rust"
cargo build --locked --manifest-path native/read-engine/Cargo.toml || exit 1
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
run cargo test --locked --manifest-path native/read-engine/Cargo.toml
run python -m pytest -q -p conftest \
    native/test_audit_indexes_parity.py native/test_review_item_parity.py \
    native/test_review_queue_parity.py native/test_curation_read_parity.py \
    native/test_read_door_lookups.py \
    -k 'same_bytes or closes_its_page or projection or categories or two_groups or open_item or due'

echo '=== Release timings on generated vaults ==='
cargo build --locked --release --manifest-path native/read-engine/Cargo.toml || exit 1
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
cat > "$T/test_upkeep_timing.py" <<'PY'
import asyncio
import json
import statistics
import time
from collections import Counter
from pathlib import Path

import pytest

from evermatter import audit
from test_audit_whole_parity import WIDE, side
from test_review_queue_parity import Side as Ranked, page
from test_search_parity import serving


@WIDE
@pytest.mark.parametrize("size", [32, 256, 1024])
def test_upkeep_timing(side, engine, size):
    async def measure():
        async with serving():
            await side.write({
                f"Notes/Instrument {index}.md": page(
                    f"Instrument {index}", f"An invented reading for instrument {index}.",
                    type="insight", status="active", updated="2020-01-01",
                )
                for index in range(size)
            })
            ranked = Ranked(side.root, side.engine, side.managed)
            calls = (
                ("ranked-stale", ranked, {"mode": "stale"}),
                ("duplicates", side, {"categories": sorted(audit.DUPLICATE_CATEGORIES)}),
                ("whole-audit", side, {}),
            )
            for name, reader, arguments in calls:
                await asyncio.to_thread(reader.python, arguments)
                await asyncio.to_thread(reader.ask, arguments)
                elapsed = {"python_ms": [], "rust_ms": []}
                outcomes = Counter()
                matches = 0

                def timed(key, read):
                    start = time.perf_counter()
                    try:
                        return read(arguments)
                    finally:
                        elapsed[key].append((time.perf_counter() - start) * 1000)

                for repetition in range(7):
                    functions = (
                        ("python_ms", reader.python),
                        ("rust_ms", reader.ask),
                    )
                    if repetition % 2:
                        functions = functions[::-1]
                    replies = {}
                    for key, read in functions:
                        replies[key] = await asyncio.to_thread(timed, key, read)
                    answer = replies["rust_ms"]
                    outcomes[answer.status if answer.served else answer.reason or answer.status] += 1
                    if answer.served:
                        matches += json.dumps(answer.reply, ensure_ascii=False) == replies["python_ms"]

                memory = Path(f"/proc/{engine[0].pid}/status").read_text()
                rss = next(line.split()[1] for line in memory.splitlines() if line.startswith("VmHWM:"))
                print(json.dumps({
                    "pages_added": size, "layout_prefix": side.managed, "case": name,
                    "matches": matches, "outcomes": outcomes, "engine_peak_rss_kib": int(rss),
                    "elapsed": {key: {"n": len(values), "p50": statistics.median(values), "max": max(values)}
                                for key, values in elapsed.items()},
                }), flush=True)
                assert sum(outcomes.values()) == 7

    asyncio.run(measure())
PY
run python -m pytest --rootdir "$W" -q -s -p conftest "$T/test_upkeep_timing.py" -k nested
echo "Sections with unexpected exit status: $errors"
exit "$((errors != 0))"

export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
if ! cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then grep -aE -A25 "^(error|warning)" $T/build.txt | head -500; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; fi
cat > $T/test_long_hunt.py <<'E'
"""A long run of the generators of native/test_search_hunt.py. Every difference goes to a file in HUNT_OUT."""
import asyncio, json, os, random, time

import pytest
import test_search_hunt as hunt

for name, held in vars(hunt).items():
    if name == "side" or isinstance(held, type(hunt.conftest._isolate_state_root)):
        globals().setdefault(name, held)
SECONDS = int(os.environ["HUNT_SECONDS"])
pytestmark = pytest.mark.timeout(SECONDS + 300)


@pytest.mark.parametrize("form", ["ordinary", "newer", "listing"])
@pytest.mark.parametrize("seed", [int(seed) for seed in os.environ["HUNT_SEEDS"].split(",")])
def test_long(side, form, seed):
    tally = hunt.Tally()
    kinds = {"ordinary": {}, "newer": {"asks": hunt.newer_request, "writes": hunt.page_of_units},
             "listing": {"asks": hunt.listing_request}}[form]

    async def run():
        async with hunt.serving() as client:
            await side.begin(client)
            await hunt.generate(side, client, random.Random(f"{seed}/{form}"), tally, time.monotonic() + SECONDS, **kinds)

    try:
        asyncio.run(run())
    finally:
        counts = {"form": form, "seed": seed, "vaults": tally.vaults, "requests": tally.requests, "outcomes": dict(tally.outcomes)}
        with open(f"{os.environ['HUNT_OUT']}/{form}-{seed}.jsonl", "w") as out:
            print(json.dumps(counts | {"differences": len(tally.found)}), file=out)
            for found in tally.found:
                print(json.dumps({"form": form, "seed": seed, **found}, ensure_ascii=False), file=out)
    assert not tally.found, len(tally.found)
    assert tally.outcomes["served"] > 40, tally.outcomes
E
export HUNT_SECONDS=900 HUNT_SEEDS=11,12,13,14 HUNT_OUT=$T/found; mkdir $HUNT_OUT
TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q --tb=short -rf -n 4 $T/test_long_hunt.py > $T/out.txt 2>&1; code=$?
echo "long exit $code, at $SECONDS s"; tail -60 $T/out.txt | cut -c1-400
python - $HUNT_OUT/*.jsonl <<'E'
import collections, json, sys
rows = [json.loads(line) for name in sys.argv[1:] for line in open(name)]
counts, found = [row for row in rows if "requests" in row], [row for row in rows if "difference" in row]
total = collections.Counter()
for row in counts:
    print({name: value for name, value in row.items() if name != "outcomes"}, "served", row["outcomes"].get("served", 0))
    total.update(row["outcomes"])
print("ALL REQUESTS", sum(row["requests"] for row in counts), "DIFFERENCES", len(found), "OUTCOMES", dict(total))
for row in sorted(found, key=lambda row: len(row["difference"]) + len(json.dumps(row["texts"])) / 50)[:25]:
    print("==== FOUND", row["form"], row["seed"], json.dumps(row["args"], ensure_ascii=False)[:1200]); print(row["difference"][:2500])
for row in sorted(found, key=lambda row: len(json.dumps(row["texts"])))[:3]:
    print("==== VAULT of", json.dumps(row["args"], ensure_ascii=False)[:600]); print(json.dumps(row["texts"], ensure_ascii=False)[:30000])
enough = sum(row["requests"] for row in counts) >= 3000
print("ENOUGH" if enough else "TOO FEW REQUESTS")
sys.exit(not enough)
E
few=$?; [ $code = 0 ] && [ $few = 0 ] && echo "ALL GREEN" || { echo "RED: long $code, enough $few"; exit 1; }

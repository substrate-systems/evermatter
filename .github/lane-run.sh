export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_READ_ENGINE_DEBUG_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
# The Python of a service, as in ci.yml.
export UV_PYTHON=3.13
# As ci.yml does it: the vector comparison builds its small encoders with onnx, at the version that the lock names.
{ uv sync --frozen --extra embeddings-onnx && uv export --frozen --extra embeddings --no-hashes --no-emit-project > $T/locked.txt \
  && uv pip install onnx --constraints $T/locked.txt; } > $T/sync.txt 2>&1 || { tail -30 $T/sync.txt; echo "RED: NO ONNX, THE RUN ENDS HERE"; exit 1; }
# The whole text of a red step stays in the log, which is sealed.
step() { local name=$1; shift; "$@" > $T/$name.txt 2>&1; local code=$?; echo "$name exit $code, at $SECONDS s"
  grep -aE "^FAILED|^ERROR|^SKIPPED| passed| failed|^test result" $T/$name.txt | cut -c1-400 | sort -u | head -60
  [ $code = 0 ] || { RED="$RED $name"; echo "---- $name"; tail -500 $T/$name.txt | cut -c1-700; echo "---- end of $name"; }; }
tested() { TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -q --timeout=1500 --tb=short -rfs "$@"; }
native() { tested -p conftest "$@"; }
if ! cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then grep -aE -A25 "^(error|warning)" $T/build.txt | head -500; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; fi
echo "built at $SECONDS s"
S=native/read-engine/src LEFT=0
step lint bash native/lint.sh
step crate cargo test --locked --manifest-path $M
step ruff ruff check . --select F
step style ruff check benchmarks/read_conformance/engine.py native/test_folded_names_parity.py native/test_page_links_parity.py native/test_page_roles_parity.py native/test_query_records_parity.py native/test_read_door_search.py native/test_read_door_service.py native/test_read_page_parity.py native/test_read_units_parity.py native/test_search_hunt.py native/test_search_parity.py native/test_vector_search_parity.py src/evermatter/face_groups.py src/evermatter/read_door.py src/evermatter/read_door_ingress.py src/evermatter/read_door_process.py src/evermatter/read_door_records.py src/evermatter/read_door_search.py src/evermatter/read_door_serve.py src/evermatter/read_engine_client.py src/evermatter/read_engine_search_state.py tests/test_face_operations.py tests/test_read_door_on.py tests/test_read_door_search.py tests/test_read_door_serve.py 
step hunt native native/test_search_hunt.py -n 4
# mutant NAME FILE FROM TO TESTS...: the rule changed in one place must make one of these tests fail.
mutant() {
  local name=$1 file=$2 from=$3 to=$4; shift 4; cp "$file" $T/kept
  FROM=$from TO=$to python - "$file" <<'E' || { echo "MUTANT $name: THE TEXT IS NOT THERE ONCE"; LEFT=1; return; }
import os, sys
text = open(sys.argv[1]).read()
if text.count(os.environ["FROM"]) != 1:
    sys.exit(1)
open(sys.argv[1], "w").write(text.replace(os.environ["FROM"], os.environ["TO"]))
E
  if cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then
    native "$@" -x > $T/out.txt 2>&1
    local code=$?
    if [[ $code = [12] ]] && grep -qaE "^FAILED" $T/out.txt; then echo "MUTANT $name: red as it must be, at $SECONDS s"; grep -aE "^FAILED|^E  " $T/out.txt | cut -c1-260 | sort -u | head -4
    else echo "MUTANT $name: exit $code, NOT CAUGHT, at $SECONDS s"; tail -3 $T/out.txt | cut -c1-300; LEFT=1; fi
  else echo "MUTANT $name: DOES NOT BUILD"; grep -aE -A6 "^error" $T/build.txt | head -12; LEFT=1; fi
  cp $T/kept "$file"
}
mutant "a page whose lines are counted in two ways is read" $S/search/unit_search.rs "            || stored.body.contains(|c: char| c != '\n' && query::breaks(c))" "" native/test_search_hunt.py -k another_line_break
[ $LEFT = 0 ] || RED="$RED mutant"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 || RED="$RED rebuild"
cat > $T/test_long_hunt.py <<'E'
"""A long run of the generators of native/test_search_hunt.py. Every difference goes to a file in HUNT_OUT."""
import asyncio, contextlib, faulthandler, json, os, random, sqlite3, time, traceback

import pytest
import test_search_hunt as hunt
import test_search_parity as parity

for name, held in vars(hunt).items():
    if name == "side" or isinstance(held, type(hunt.conftest._isolate_state_root)):
        globals().setdefault(name, held)
SECONDS = int(os.environ["HUNT_SECONDS"])
pytestmark = pytest.mark.timeout(SECONDS + 300)


def stopped(root, name):
    """Write where a run stopped, what still waits in the store and what each thread does."""
    with open(name, "w") as out:
        traceback.print_exc(file=out)
        with contextlib.closing(sqlite3.connect(f"file:{parity.connection.store_path(root)}?mode=ro", uri=True)) as store:
            for table in ("store_derivation_queue", "store_projection_queue"):
                print(table, store.execute(f"SELECT * FROM {table} LIMIT 8").fetchall(), file=out)
        print("status", parity.mode.status(root), file=out, flush=True)
        faulthandler.dump_traceback(out)


@pytest.mark.parametrize("form, seed", [pair.split(":") for pair in os.environ["HUNT"].split(",")])
def test_long(side, form, seed):
    tally = hunt.Tally()
    kinds = {"ordinary": {}, "newer": {"asks": hunt.newer_request, "writes": hunt.page_of_units},
             "listing": {"asks": hunt.listing_request}}[form]

    async def run():
        async with hunt.serving() as client:
            await side.begin(client)
            try:
                async with asyncio.timeout(SECONDS + 200):
                    await hunt.generate(side, client, random.Random(f"{seed}/{form}"), tally, time.monotonic() + SECONDS, **kinds)
            except BaseException:
                stopped(side.root, f"{os.environ['HUNT_OUT']}/{form}-{seed}.stopped")
                raise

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
export HUNT_SECONDS=900 HUNT=newer:12,newer:14,ordinary:12,newer:21,newer:22,newer:23,ordinary:21,newer:24 HUNT_OUT=$T/found; mkdir $HUNT_OUT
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
few=$?; for stop in $HUNT_OUT/*.stopped; do [ ! -e "$stop" ] || { echo "==== STOPPED $stop"; cut -c1-1500 "$stop" | head -400; }; done
[ $code = 0 ] && [ $few = 0 ] || RED="$RED long"
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN"

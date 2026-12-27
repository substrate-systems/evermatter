export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) M=native/read-engine/Cargo.toml S=native/read-engine/src; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1 LEFT=0
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo --version && cargo build --locked --manifest-path $M > $T/build.txt 2>&1 || { tail -20 $T/build.txt; echo "NO ENGINE"; exit 1; }
# mutant NAME FILE FROM TO TESTS...: the rule changed in one place must make one of these tests fail.
mutant() {
  local name=$1 file=$S/$2 from=$3 to=$4; shift 4; cp "$file" $T/kept.rs
  FROM=$from TO=$to python - "$file" <<'E' || { echo "MUTANT $name: THE TEXT IS NOT THERE ONCE"; LEFT=1; return; }
import os, sys
text = open(sys.argv[1]).read()
if text.count(os.environ["FROM"]) != 1:
    sys.exit(1)
open(sys.argv[1], "w").write(text.replace(os.environ["FROM"], os.environ["TO"]))
E
  if cargo build --locked --manifest-path $M > $T/build.txt 2>&1; then
    TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q -x --timeout=900 --tb=short -rf -n 3 "$@" > $T/out.txt 2>&1
    local code=$?
    if [[ $code = [12] ]] && grep -qaE "^FAILED" $T/out.txt; then echo "MUTANT $name: red as it must be, at $SECONDS s"; grep -aE "^FAILED|^E  " $T/out.txt | cut -c1-260 | sort -u | head -4
    else echo "MUTANT $name: exit $code, NOT CAUGHT, at $SECONDS s"; tail -3 $T/out.txt | cut -c1-300; LEFT=1; fi
  else echo "MUTANT $name: DOES NOT BUILD"; grep -aE -A6 "^error" $T/build.txt | head -12; LEFT=1; fi
  cp $T/kept.rs "$file"
}
L=native/test_page_links_parity.py R=native/test_page_roles_parity.py P=native/test_search_parity.py
Q="native/test_query_records_parity.py -k statement"
# The unchanged code first: a test that is red without a mutant would make each mutant look caught.
TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -p conftest -q --timeout=900 --tb=short -rf -n 3 $Q > $T/control.txt 2>&1; code=$?
echo "CONTROL exit $code, at $SECONDS s"; grep -aE "^FAILED|^E  | passed| failed" $T/control.txt | cut -c1-400 | head -20
[ $code = 0 ] || { echo "RED WITHOUT A MUTANT: THE RUN ENDS HERE"; exit 1; }
mutant "a combined SELECT has no unit" records/statement.rs "declared(token).filter(|_| !compound)?" "declared(token)?" $Q
mutant "the row that a reference names" records/statement.rs "Origin::Target => Err(Reason::StatementColumn)," "Origin::Target => Ok(Cell::Key)," $Q
# How long a statement takes in each process, on an invented register. It decides nothing: the times are read, not judged.
cat > native/test_speed_of_a_statement.py <<'E'
import asyncio
import statistics
import time

from test_query_records_parity import *  # noqa: F403 - the fixtures and helpers of the parity tests
from test_query_records_parity import (
    CID, HARBOR, WORKS, call, collection, owner_principal, read_door_records, read_door_serve, request_scope, statement)

TEXTS = {
    "few": 'SELECT vessel, tons FROM "Harbor works" WHERE crew = 3 ORDER BY tons DESC LIMIT 10',
    "sums": 'SELECT rig, count(*) AS n, sum(tons) AS total FROM "Harbor works" GROUP BY rig ORDER BY rig',
    "wide": 'SELECT vessel, built, tons, crew, afloat, rig, note FROM "Harbor works" ORDER BY vessel LIMIT 50',
}


def row(at):
    return {"vessel": f"Vessel {at:05}", "built": "2001-02-03", "tons": at / 4, "crew": at % 7, "afloat": at % 2 == 0,
            "rig": "sloop" if at % 3 else "ketch", "note": f"Mooring {at} lies between the north mole and the old quay."}


def told(name, times):
    times = sorted(1000 * value for value in times)
    print(f"SPEED {name}: median {statistics.median(times):.1f} ms, p90 {times[int(len(times) * 0.9)]:.1f} ms, of {len(times)}")


def test_speed(ask_sql, vault_root):
    async def scenario(client, asker):
        async def python(args):
            begun = time.perf_counter()
            reply = (await client.call_tool("query_records", args)).structured_content
            return time.perf_counter() - begun, reply

        def engine(args, check):
            begun = time.perf_counter()
            served = asker.query(args)
            middle = time.perf_counter()
            assert served.served, served.reason
            if check:
                with request_scope(owner_principal(surface="mcp")), read_door_serve._store_view(vault_root) as store:
                    assert read_door_records.copies_stand(store, served.reply)
            return middle - begun, time.perf_counter() - middle

        await collection(client, WORKS, HARBOR, [row(0)])
        have = 1
        for size in (100, 1000):
            for at in range(have, size):
                await call(client, "record_memory", {
                    "action": "append", "collection": WORKS, "item": row(at), "why": "Register a row"})
            have = size
            plain = {"collection": CID, "limit": 10}
            told(f"{size} rows, plain query, Python", [(await python(plain))[0] for _ in range(20)])
            told(f"{size} rows, plain query, engine", [(await asyncio.to_thread(engine, plain, False))[0] for _ in range(20)])
            for name, text in TEXTS.items():
                first, reply = await python(statement(text))
                print(f"SPEED {size} rows, {name}, Python, first: {1000 * first:.1f} ms, cached {reply['sources'][0]['cached']}")
                told(f"{size} rows, {name}, Python, again", [(await python(statement(text)))[0] for _ in range(20)])
                taken = [await asyncio.to_thread(engine, statement(text), True) for _ in range(20)]
                told(f"{size} rows, {name}, engine", [answer for answer, _ in taken])
                told(f"{size} rows, {name}, the door's check of the copies", [check for _, check in taken])

    ask_sql(scenario)
E
cargo build --release --locked --manifest-path $M > $T/build.txt 2>&1 || { tail -20 $T/build.txt; echo "NO RELEASE ENGINE"; LEFT=1; }
EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/release/evermatter-read TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native \
  python -m pytest -p conftest -q -s -p no:xdist --timeout=900 --tb=short native/test_speed_of_a_statement.py::test_speed > $T/speed.txt 2>&1
echo "speed exit $?, at $SECONDS s"; grep -aE "SPEED|^E  | passed| failed" $T/speed.txt | sed 's/^\.*SPEED/SPEED/' | cut -c1-220
if [ $LEFT = 0 ]; then echo "ALL MUTANTS CAUGHT"; else echo "SOME MUTANTS LEFT"; exit 1; fi

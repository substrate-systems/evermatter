#!/bin/bash
# The parity tests of stored links, the red proofs of the tests beside the engine's code, and what a read of a linked page costs.
set -u
cd "$W"
export TMPDIR=$T EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 CARGO_TARGET_DIR=$T/target
export PYTHONPATH=tests:native
crate=native/read-engine/Cargo.toml file=native/read-engine/src/stored_links.rs wrong=0
cargo build -q --locked --manifest-path $crate || exit 9
native() { # name, engine, arguments of pytest
  local name=$1 got; export EVERMATTER_READ_ENGINE_BINARY=$2; shift 2
  echo "== $name"
  python -m pytest -q -s -p no:cacheprovider -p conftest --timeout 900 "$@" > "$T/out.log" 2>&1; got=$?
  grep -aE "^COST|^(FAILED|ERROR)|[0-9]+ (passed|failed|error)" "$T/out.log" | cut -c1-260
  [ "$got" = 0 ] || { echo "ended with $got"; tail -60 "$T/out.log" | cut -c1-400; wrong=1; }
}
native "parity of units and stored links" "$T/target/debug/evermatter-read" native/test_read_units_parity.py
rust() { # expected exit
  cargo test --locked --manifest-path $crate stored_links > "$T/rust.log" 2>&1; local got=$?
  grep -E "^(error|test stored_links|test result)|panicked" "$T/rust.log" | grep -v " 0 passed; 0 failed" | cut -c1-200
  [ "$got" = "$1" ] && ! grep -q "^error\[" "$T/rust.log" || { echo "ended with $got, $1 was expected"; tail -40 "$T/rust.log"; wrong=1; }
}
change() { # name, old, new
  echo "== $1"
  grep -qF -- "$2" "$file" || { echo "text not found"; wrong=1; return; }
  OLD=$2 NEW=$3 python -c 'import os,sys; p=sys.argv[1]; s=open(p).read(); open(p,"w").write(s.replace(os.environ["OLD"], os.environ["NEW"], 1))' "$file"
  rust 101
  git checkout -q -- "$file"
}
echo "== as committed"; rust 0
change "a direction whose time is over gives the links it has" "self.in_time()?;" "if self.reader.control.part_over() { break }"
change "the end of the request is no refusal" "Some(reason) => Stop::Refuse(reason)," "Some(_) => Stop::Unread,"
change "a statement that cannot use the index" "AS r ON r.target_unit_id = t.id" "AS r ON +r.target_unit_id = t.id"
change "a page that no link touches still says how many" "if !touched(reader, &near)? {" "if false {"
git status --short
cat > native/test_cost_of_a_linked_read.py <<'PY'
import asyncio

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_read_units_parity import BARE, BERTH, GONE, PIER, RULES, linked_pages  # noqa: F401


def test_cost(linked_pages, vault_root, engine):  # noqa: F811
    import statistics
    import time

    from test_read_page_parity import engine_read, python_read

    from evermatter import read_engine_client

    async def scenario(client, links, shown, refused):
        engine_client = read_engine_client.ReadEngineClient(engine[1], hard_bound_ms=60000, connect_timeout=30)
        engine_client.reopen_store(1)
        for case in ("no link", "linked"):
            if case == "linked":
                for at, name in enumerate(("closes", "lamp")):
                    for to, (rel, unit) in enumerate(((BERTH, "neap"), (BERTH, "spring"), (BARE, "bare"), (GONE, "gone"), (RULES, "moor"))):
                        links.add(f"out-{at}-{to}", (PIER, name), "supports", (rel, unit))
                        links.add(f"in-{at}-{to}", (rel, unit), "supports", (PIER, name))
            spent = {"python": [], "engine with its frame": [], "engine alone": [], "frame": []}
            for _ in range(41):
                at = time.perf_counter()
                await python_read(client, {"page": PIER})
                spent["python"].append(time.perf_counter() - at)
                at = time.perf_counter()
                served = await asyncio.to_thread(engine_read, engine_client, vault_root, {"page": PIER})
                spent["engine with its frame"].append(time.perf_counter() - at)
                assert served.status == "served", served
                spent["engine alone"].append(sum(served.timings.values()) / 1000 if served.timings else 0)
                at = time.perf_counter()
                read_engine_client.read_frame_state(vault_root)
                spent["frame"].append(time.perf_counter() - at)
            for name, times in spent.items():
                print("COST", case, name, f"median {statistics.median(times[1:]) * 1000:.2f} ms, least {min(times) * 1000:.2f} ms")
            print("COST timings", served.timings)

    linked_pages(scenario)
PY
cargo build -q --release --locked --manifest-path $crate || exit 9
native "cost" "$T/target/release/evermatter-read" native/test_cost_of_a_linked_read.py
native "cost, again" "$T/target/release/evermatter-read" native/test_cost_of_a_linked_read.py
echo "WRONG $wrong"
exit $wrong

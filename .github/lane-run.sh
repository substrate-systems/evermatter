export CARGO_TARGET_DIR=$T/target
uv sync --frozen --extra embeddings-onnx && uv pip install onnx==1.23.0
(cd native/read-engine && cargo build --locked) > $T/build.txt 2>&1; echo "build $?"
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read
cat > native/test_lane_probe.py <<'EOF'
"""What the store and Python hold of a page that links the page of a collection."""
import asyncio
import json
import sqlite3
from contextlib import closing

from test_search_relations import *  # noqa: F403
from test_search_relations import CARGO, NOTES, SIGHTINGS, call, connection, index, note, published, serving, settled, side  # noqa: F401
from test_read_page_parity import built_engine, coordinator_url, engine, release, runtime_dir  # noqa: F401
from evermatter import recall_policy

for name in [name for name in globals() if name.startswith("test_")]:
    del globals()[name]


def test_probe(side):
    more, bell, rope = "It is old. " * 60, f"{NOTES}/Bell.md", f"{NOTES}/Rope.md"

    def dump(step):
        print("STEP", step, "candidate", recall_policy.is_recall_candidate(side.root, SIGHTINGS), "file", (side.root / SIGHTINGS).is_file())
        with closing(sqlite3.connect(connection.store_path(side.root))) as store:
            for sql in ("SELECT path, in_kb, in_vault, title FROM pages WHERE path IN (?1, ?2)",
                        "SELECT node_key, path, kind FROM graph_nodes WHERE path IN (?1, ?2)",
                        "SELECT relation_type, parent_relation, registry_status, origin, src_key, dst_key FROM graph_edges WHERE source_path IN (?1, ?2)",
                        "SELECT path, revision, attempts, failed_code FROM store_derivation_queue WHERE path IN (?1, ?2) OR 1"):
                print("ROWS", sql.split(" FROM ")[1].split()[0], store.execute(sql, (SIGHTINGS, bell)).fetchall())

    async def run():
        async with serving() as client:
            await side.begin(client)
            await call(client, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": SIGHTINGS, "manifest_text": CARGO, "why": "Invented sightings.", "scaffold": True}})
            await published(side.root)
            dump("created")

            async def ask(step):
                for relation in ("supports", "refines"):
                    served, oracle, _ = await side.ask(client, {"query": "bell", "options": {"relations": [relation]}})
                    print("ASKED", step, relation, served.status, served.reason, json.dumps(oracle)[:1500])

            await asyncio.to_thread(index, side.root, SIGHTINGS)
            await settled(side.root, [SIGHTINGS])
            dump("indexed")
            links = f"- supports [[{SIGHTINGS[:-3]}]]\n- refines [[{rope[:-3]}]]"
            for step in ("written", "written again"):
                await side.write({bell: note("Bell", f"The old bell, {step}. {more}\n\n## Relations\n\n{links}"),
                                  rope: note("Rope", f"The new rope. {more}")})
                dump(step)
                await ask(step)
            await asyncio.to_thread(index, side.root, SIGHTINGS)
            await settled(side.root, [SIGHTINGS, bell])
            dump("indexed again")
            await ask("indexed again")

    asyncio.run(run())
EOF
PYTHONPATH=tests python -m pytest -q -s -p conftest --timeout=300 --tb=short native/test_lane_probe.py > $T/probe.txt 2>&1; echo "probe $?"
grep -E "^(STEP|ROWS|ASKED|E  |[0-9]+ (passed|failed))|Error" $T/probe.txt | cut -c1-1700 | head -n 60
timed() { for at in $(seq 25); do python -m pytest -q --timeout=120 --tb=line tests/test_read_door_serve.py -k waits_for_the_saves_of_its_login 2>&1 | tail -n 1; done | sed 's/ in .*//' | sort | uniq -c; }
echo "== the timing test at this commit"; timed
git checkout -q HEAD^ -- src tests
echo "== the timing test at the commit before"; timed

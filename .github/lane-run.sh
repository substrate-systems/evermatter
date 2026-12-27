set -eu
export M=native/read-engine/Cargo.toml CARGO_BUILD_JOBS=2 CARGO_TARGET_DIR="$T/target"
export PYTHONPATH=src:tests:benchmarks:native HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1
export EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
export PYTHONDONTWRITEBYTECODE=1
mkdir -p "$T" /tmp/ct
export TMPDIR=/tmp/ct
export CELL_CPUS=$(python -c 'import os; print(",".join(map(str, sorted(os.sched_getaffinity(0))[:2])))')
cat > "$T/cell-budget.sh" <<'LIMIT'
set -eu
relative=$(sed -n 's/^0:://p' /proc/self/cgroup)
limit=3221225472
at="/sys/fs/cgroup${relative%/}"
held=0
while :; do
    if [ -r "$at/memory.max" ]; then
        maximum=$(cat "$at/memory.max")
        if [ "$maximum" != max ] && [ "$maximum" -le "$limit" ]; then
            echo "CELL memory limit $maximum bytes"
            held=1
            break
        fi
    fi
    if [ "$at" = /sys/fs/cgroup ]; then break; fi
    at=${at%/*}
done
if [ "$held" -ne 1 ]; then echo "CELL no 3 GiB memory cap"; exit 75; fi
taskset -c "$CELL_CPUS" python -c 'import os; assert len(os.sched_getaffinity(0)) == 2; print("CELL affinity", len(os.sched_getaffinity(0)))'
status=0
taskset -c "$CELL_CPUS" "$@" || status=$?
if [ -r "$at/memory.peak" ]; then echo "CELL group peak $(cat "$at/memory.peak") bytes"; fi
exit "$status"
LIMIT
cell() {
    if bash "$T/cell-budget.sh" true; then
        bash "$T/cell-budget.sh" "$@"
    elif systemd-run --user --scope --quiet -p MemoryMax=3G -p MemorySwapMax=0 -p CPUQuota=200% bash "$T/cell-budget.sh" true; then
        systemd-run --user --scope --quiet -p MemoryMax=3G -p MemorySwapMax=0 -p CPUQuota=200% bash "$T/cell-budget.sh" "$@"
    elif sudo -n true; then
        local group="/sys/fs/cgroup/meaning-$$"
        sudo -n mkdir "$group" || return 75
        (
            printf '%s\n' 3221225472 | sudo -n tee "$group/memory.max" >/dev/null
            printf '%s\n' 0 | sudo -n tee "$group/memory.swap.max" >/dev/null
            printf '%s\n' "200000 100000" | sudo -n tee "$group/cpu.max" >/dev/null
            printf '%s\n' "$BASHPID" | sudo -n tee "$group/cgroup.procs" >/dev/null
            exec bash "$T/cell-budget.sh" "$@"
        ) && { sudo -n rmdir "$group"; return 0; }
        local status=$?
        sudo -n rmdir "$group"
        return "$status"
    else
        return 75
    fi
}

cell true
uv sync --frozen --extra embeddings-onnx
uv pip install onnx==1.23.0
python scripts/validate-public-artifacts.py --repository
cargo build --locked --manifest-path "$M" --release

cat >> native/test_cell_meaning.py <<'PY'


@pytest.mark.timeout(1400)
@pytest.mark.parametrize("scale", [500, 10_000, 30_000], ids=lambda size: f"scale-{size}")
def test_scaled_search(vault_root, engine, owners_searches, monkeypatch, caplog, scale):
    from collections import Counter
    from hashlib import sha256
    import os
    from pathlib import Path
    from threading import Event, Thread

    from evermatter import epistemic_graph as graph, find_corpus, lexstore, memory_refs
    from evermatter.collection_store import connection

    def rss(pid):
        values = Path(f"/proc/{pid}/status").read_text()
        return int(values.split("VmRSS:")[1].split()[0]) / 1024

    def contents(title, text):
        return f"---\ntype: insight\ntitle: {title}\n---\n\n# {title}\n\n{text}\n"

    def enlarge(root, size, anchor):
        basis = lexstore.catalogue_type_basis(root)
        with (closing(sqlite3.connect(connection.store_path(root), timeout=10)) as store,
              closing(sqlite3.connect(index_paths.sidecar_path(root), timeout=10)) as disk):
            def clone(table):
                fields = [r[1] for r in store.execute(f"pragma table_info({table})")]
                row = store.execute(f"select * from {table} where path=?", (anchor,)).fetchone()
                assert row, table
                original = dict(zip(fields, row))
                line = f"INSERT INTO {table} (" + ",".join(fields) + ") VALUES (" + ",".join("?" * len(fields)) + ")"

                def insert(**kwargs):
                    values = original | kwargs
                    store.execute(line, [values[field] for field in fields])

                return insert

            save_page, manifest = map(clone, ("store_pages", "store_manifest"))
            n = disk.execute("SELECT count(DISTINCT file_path) FROM chunks").fetchone()[0]
            mtime = disk.execute("SELECT file_mtime FROM chunks WHERE file_path=?", (anchor,)).fetchone()[0]
            stamp = int(mtime * 1e9)
            rng = random.Random(381 + n)
            for start in range(n, size, 48):
                batch = []
                indices = range(start, min(start + 48, size))
                texts = [" ".join(rng.choices(WORDS[:9], k=20)) + f" {i}" for i in indices]
                for i, text, vec in zip(indices, texts, embeddings.embed_texts(texts, is_query=False), strict=True):
                    title = f"Reading {i}"
                    path = f"{INSIGHTS}/{title}.md"
                    body = contents(title, text).encode()
                    digest = sha256(body).hexdigest()
                    page = find_corpus.parse_page(root / path, mtime, root, content=body, resolved_relative=path)
                    assert page
                    rows = lexstore.page_rows(root, path, body, page=page, state=None, mtime_ns=stamp,
                                              in_kb=True, in_vault=True, owner_type_basis=basis)
                    identity = memory_refs.identity_row(root, path, body)
                    assert identity is not None
                    if not os.environ.get("TEST_NO_PROJECTION"):
                        # Python mints short ids from these bytes after releasing the hits.
                        (root / path).write_bytes(body)
                        os.utime(root / path, ns=(stamp, stamp))
                    batch.append((path, title, text, body, digest, page, rows, identity, vec.tobytes()))

                # Never hold the store writer while encoding or projecting the generated pages.
                with store, disk:
                    for path, title, text, body, digest, page, rows, identity, raw in batch:
                        lexstore.write_page_rows(store, rows)
                        memory_refs.replace_identity_row(store, path, identity)
                        save_page(path=path, body=body, sha256=digest, size=len(body),
                                  frontmatter_json=json.dumps(dict(type="insight", title=title)))
                        manifest(path=path, sha256=digest, size=len(body))
                        disk.execute("INSERT INTO chunks VALUES(?,0,?,?,?)", (path, text, raw, mtime))
                        disk.execute("INSERT INTO store_page_vectors(file_path,sha256,revision) VALUES(?,?,1)",
                                     (path, digest))
                        graph._insert_node(store, graph.GraphNode(node_key=graph.page_file_key(path), kind="file",
                            path=path, anchor="page", title=title, text=title, source_hash=digest, page_type=page.page_type))
                    graph._bump_generation(store)
            counts = disk.execute("SELECT count(DISTINCT file_path), count(*) FROM chunks").fetchone()
            checked, covered, identified = store.execute("""
                SELECT count(*), count(g.node_key), count(ids.path)
                FROM store_pages p
                LEFT JOIN graph_nodes g ON p.path=g.path AND g.kind='file' AND g.source_hash=p.sha256
                LEFT JOIN identities ids ON ids.path=p.path WHERE p.path GLOB ? AND p.path != ?
                """, (f"{INSIGHTS}/Reading *.md", anchor)).fetchone()
            print("CELL fixture", size, counts, "graph/identity", covered, identified, "of", checked, flush=True)
            assert counts[0] == size and covered == identified == checked and checked >= size - n

    async def scenario(client, reader, _log):
        root = vault_root
        anchor = f"{INSIGHTS}/Reading 0.md"
        await prepare(client, root, {anchor: contents("Reading 0", "kelp stone wall")})
        await asyncio.to_thread(enlarge, root, scale, anchor)
        await settled(root, [anchor])
        queries = [{"query": f"lantern pilot {n}", "limit": 5} for n in range(80)]
        warm = await asyncio.to_thread(engine_search, reader, root, queries[0])
        print("CELL warm", scale, warm.status, warm.reason, flush=True)

        def sample():
            worker = rss(os.getpid())
            return worker, worker + rss(engine[0].pid)

        peaks = {"rust": 0.0, "python": 0.0}
        measured = {"rust": [], "python": []}
        counts = Counter()
        declined = Counter()
        active = None
        stopped = Event()

        def watch():
            while not stopped.wait(0.005):
                arm = active
                if arm is not None:
                    worker, total = sample()
                    peaks[arm] = max(peaks[arm], total if arm == "rust" else worker)

        sampler = Thread(target=watch, daemon=True)
        sampler.start()
        try:
            for i, args in enumerate(queries):
                pair = {}
                for arm in (("rust", "python") if i % 2 else ("python", "rust")):
                    active = arm
                    began = time.perf_counter()
                    if arm == "rust":
                        got = await asyncio.to_thread(engine_search, reader, root, args)
                    else:
                        want = await python_search(client, args)
                    pair[arm] = 1000 * (time.perf_counter() - began)
                    worker, total = sample()
                    peaks[arm] = max(peaks[arm], total if arm == "rust" else worker)
                    active = None
                if not want.get("hits") or "notice" in want or "error" in want:
                    counts["python_incomplete"] += 1
                elif not got.served:
                    assert got.reason and got.reply is None, (i, got)
                    declined[got.reason] += 1
                    counts["handback"] += 1
                elif json.dumps(got.reply) != json.dumps(want):
                    counts["different"] += 1
                    if counts["different"] == 1:
                        print("CELL first difference", i, str(got.reply)[:900], str(want)[:900], flush=True)
                else:
                    counts["equal"] += 1
                    for arm, elapsed in pair.items():
                        measured[arm].append(elapsed)
        finally:
            stopped.set()
            sampler.join()
        print("CELL outcomes", scale, dict(counts), "handback reasons", dict(declined), flush=True)
        locks = [record for record in caplog.records
                 if record.exc_info and "database is locked" in str(record.exc_info[1])]
        print("CELL lock warnings", scale, len(locks), [record.name for record in locks], flush=True)
        for arm, times in measured.items():
            timings = [round(float(value), 2) for value in np.percentile(times, [50, 95, 100])] if times else None
            print("CELL timing", scale, arm, "matched", len(times), "ms median/p95/max", timings,
                  "peak sampled RSS MiB", round(peaks[arm], 1), flush=True)
        assert counts["equal"] + counts["handback"] == len(queries), dict(counts)
        assert counts["equal"] >= 40, dict(counts)
        assert not locks, "fixture or query contended with the registry writer"

    with cell(vault_root, engine, monkeypatch, embedding_index.EmbeddingIndex.DISK_BLOCK_ROWS):
        owners_searches(scenario)
PY
fail=0
export TEST_NO_PROJECTION=1
if cell python -m pytest -p conftest -q -s --tb=short -rfs native/test_cell_meaning.py -k scale-500 > "$T/scale-red.log" 2>&1; then
    echo "Projection regression did not go red"
    fail=1
else
    grep -E '^CELL |^FAILED | failed|^E +AssertionError' "$T/scale-red.log" || cat "$T/scale-red.log"
    if ! grep -Eq 'CELL outcomes 500.*different.*80' "$T/scale-red.log"; then fail=1; fi
fi
unset TEST_NO_PROJECTION
cell python -m pytest -p conftest -q -s --tb=short -rfs native/test_cell_meaning.py -k test_scaled_search || fail=1
exit "$fail"

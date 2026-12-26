set -eu
export M=native/read-engine/Cargo.toml CARGO_BUILD_JOBS=2 CARGO_TARGET_DIR="$T/target"
export EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:tests:benchmarks:native HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/release/evermatter-read"
uv sync --frozen --extra embeddings-onnx
uv pip install onnx==1.23.0
cargo build --locked --manifest-path "$M" --release
taskset -pc "$(python -c 'import os;print(",".join(map(str,sorted(os.sched_getaffinity(0))[:2])))')" $$
cat >> native/test_cell_meaning.py <<'PY'

@pytest.mark.timeout(1400)
def test_scale(vault_root, engine, owners_searches, monkeypatch):
    from evermatter import epistemic_graph as graph, find_corpus, lexstore, memory_refs
    from evermatter.collection_store import connection
    import os, hashlib
    from pathlib import Path
    from collections import Counter

    def rss(pid, key="VmRSS"):
        return int(Path(f"/proc/{pid}/status").read_text().split(key + ":")[1].split()[0]) / 1024

    def contents(title, text):
        return f"---\ntype: insight\ntitle: {title}\n---\n\n# {title}\n\n{text}\n"

    def enlarge(root, size, anchor):
        basis = lexstore.catalogue_type_basis(root)
        with closing(sqlite3.connect(connection.store_path(root), timeout=10)) as store, closing(sqlite3.connect(index_paths.sidecar_path(root), timeout=10)) as disk:
            def clone(table):
                fields = [r[1] for r in store.execute(f"pragma table_info({table})")]
                row = store.execute(f"select * from {table} where path=?", (anchor,)).fetchone()
                assert row, table
                original = dict(zip(fields, row))
                line = f"INSERT INTO {table} (" + ",".join(fields) + ") VALUES (" + ",".join("?" * len(fields)) + ")"
                def insert(**kwargs):
                    values = original | kwargs
                    store.execute(line, [values[f] for f in fields])
                return insert
            saved, manifest = map(clone, ["store_pages","store_manifest"])
            n = disk.execute("select count(distinct file_path) from chunks").fetchone()[0]
            mtime = disk.execute("select file_mtime from chunks where file_path=?", (anchor,)).fetchone()[0]
            rng = random.Random(381 + n)
            with store, disk:
                for at in range(n, size, 48):
                    nums = range(at, min(at+48,size))
                    texts = [" ".join(rng.choices(WORDS[:9],k=20)) + f" {i}" for i in nums]
                    vecs = embeddings.embed_texts(texts, is_query=False)
                    for i,text,vec in zip(nums,texts,vecs,strict=True):
                        title = f"Reading {i}"
                        path = f"{INSIGHTS}/{title}.md"
                        body = contents(title,text).encode()
                        sha = hashlib.sha256(body).hexdigest()
                        page = find_corpus.parse_page(root / path,mtime,root,content=body,resolved_relative=path)
                        assert page
                        rows = lexstore.page_rows(root,path,body,page=page,state=None,mtime_ns=int(mtime*1e9),
                                                  in_kb=True,in_vault=True,owner_type_basis=basis)
                        lexstore.write_page_rows(store,rows)
                        identity = memory_refs.identity_row(root,path,body)
                        assert identity is not None
                        memory_refs.replace_identity_row(store,path,identity)
                        saved(path=path,body=body,sha256=sha,size=len(body),frontmatter_json=json.dumps(dict(type="insight",title=title)))
                        manifest(path=path,sha256=sha,size=len(body))
                        disk.execute("insert into chunks values(?,0,?,?,?)",(path,text,vec.tobytes(),mtime))
                        disk.execute("insert into store_page_vectors(file_path,sha256,revision) values(?,?,1)", (path,sha))
                        # These generated pages have no links. Each needs its own file node before a graph read.
                        graph._insert_node(store,graph.GraphNode(node_key=graph.page_file_key(path),kind="file",path=path,
                                           anchor="page",title=title,text=title,source_hash=sha,page_type=page.page_type))
                graph._bump_generation(store)
            counts = disk.execute("select count(distinct file_path), count(*) from chunks").fetchone()
            checked, covered, identified = store.execute("""SELECT count(*), count(g.node_key), count(ids.path) FROM store_pages p
                LEFT JOIN graph_nodes g ON p.path=g.path AND g.kind='file' AND g.source_hash=p.sha256
                LEFT JOIN identities ids ON ids.path=p.path
                WHERE p.path GLOB ? AND p.path != ?""", (f"{INSIGHTS}/Reading *.md",anchor)).fetchone()
            print("CELL scale", size, "pages/chunks",counts,"graph and identity",covered,identified,checked,flush=True)
            assert counts[0] == size and covered == identified == checked and checked >= size - n

    async def scenario(client, reader, log):
        root = vault_root
        anchor = f"{INSIGHTS}/Reading 0.md"
        await prepare(client,root,{anchor:contents("Reading 0","kelp stone wall")})
        assert (await asyncio.to_thread(engine_search,reader,root,{"query":"lantern"})).served
        queries = [{"query": f"lantern pilot {n}", "limit": 5} for n in range(80)]
        outcomes = []
        for size in (500,10000,30000):
            await asyncio.to_thread(enlarge,root,size,anchor)
            measured = {"rust":[], "python":[]}
            peaks = {"rust": [],"python":[]}
            fall = Counter()
            wrong = equal = 0
            for i,args in enumerate([queries[0],*queries]):
                pair = {}
                for which in (["rust","python"] if i%2 else ["python","rust"]):
                    start = time.perf_counter()
                    if which == "rust":
                        got = await asyncio.to_thread(engine_search,reader,root,args)
                    else:
                        want = await python_search(client,args)
                    pair[which] = 1000*(time.perf_counter() - start)
                    peaks[which].append((rss(os.getpid()),rss(engine[0].pid)))
                if not i:
                    print("CELL warm",size,got.status,got.reason,flush=True)
                    continue
                if not got.served:
                    fall[got.reason] += 1
                elif json.dumps(got.reply) != json.dumps(want) or not want.get("hits"):
                    wrong += 1
                    if wrong == 1: print("CELL diff",str(got.reply)[:900],str(want)[:900],flush=True)
                else:
                    equal += 1
                    for which in pair:
                        measured[which].append(pair[which])
                    if equal == 40:
                        break
            print("CELL outcomes",size,"paired",equal,"wrong or empty",wrong,"declined",fall,
                  "process high water MiB worker/engine",rss(os.getpid(),"VmHWM"),rss(engine[0].pid,"VmHWM"),flush=True)
            for which, times in measured.items():
                if times:
                    print("CELL", size, which, "n",len(times),"median/p95/max", *(round(float(x),2) for x in np.percentile(times,[50,95,100])), "peak sampled RSS worker/engine/combined MiB", *(round(max(func(v) for v in peaks[which]),1) for func in (lambda v:v[0],lambda v:v[1],sum)), flush=True)
            outcomes.append((size,wrong,equal))
        assert all(wrong == 0 and equal == 40 for _,wrong,equal in outcomes), outcomes
    with cell(vault_root,engine,monkeypatch,embedding_index.EmbeddingIndex.DISK_BLOCK_ROWS):
        owners_searches(scenario)
PY
python -m pytest -p conftest -q -s --tb=short -rfs native/test_cell_meaning.py -k test_scale

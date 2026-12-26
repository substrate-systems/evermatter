export M=native/read-engine/Cargo.toml CARGO_BUILD_JOBS=2 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
export CARGO_TARGET_DIR=$(realpath native/read-engine/target)
export T=${RUN_TMP:-${T:?}}
export TMPDIR=$(mktemp -d /tmp/cell-meaning.XXXXXXXX)
trap 'rmdir "$TMPDIR" 2>/dev/null || true' EXIT
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:tests:benchmarks:native HF_HUB_OFFLINE=1 OPENBLAS_NUM_THREADS=1
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
uvpin="$HOME/scratch/rust-core/uvpin/bin/uv"
"$uvpin" sync --frozen --extra embeddings-onnx > $T/sync 2>&1 && "$uvpin" pip install onnx==1.23.0 >> $T/sync 2>&1 || { tail -12 $T/sync; exit 1; }
cargo build --locked --manifest-path $M >$T/build 2>&1 || { tail -105 $T/build; exit 1; }
grep -A6 '^warning' $T/build | head -32
echo BUILT
run_tests() {
name=$1; shift
python -m pytest -p conftest -q --tb=short -rfs -s "$@" >$T/$name 2>&1; echo "$name exit=$?"
grep -aE 'CELL |^(=+ )?[0-9]+ (passed|failed|skipped|errors?|deselected)[, ]|^(FAILED|ERROR|SKIPPED) ' $T/$name | cut -c1-220 |tail -50
grep -aE '^E  |^native/|^src/evermatter/' $T/$name | cut -c1-360 |head -100
tail -4 $T/$name | cut -c1-360
}
export R=src/evermatter
cargo test --locked --manifest-path $M search::disk:: >"$T/disk" 2>&1; echo "Rust disk $?"
tail -18 "$T/disk"
# The public base gave the engine no frame in the cell. Keep precisely that code with today's probes.
cp "$R/read_engine_search_state.py" "$T/frame.py"
cp "$R/read_door_serve.py" "$T/serve.py"
git show 3310dd09019748b4061690017703f0e476c86b42:$R/read_engine_search_state.py > $T/before && grep -q 'or cloud_cell.resource_policy() == "service-v1"' $T/before && cp $T/before "$R/read_engine_search_state.py" || { echo 'ORIGINAL MISSING'; exit 1; }
sed -i 's/raise Pass("full_list")/return given, {}/' "$R/read_door_serve.py"
run_tests red native/test_cell_meaning.py native/test_recall_parity.py native/test_query_records_parity.py -k 'test_cell_search_draws or test_one_query or test_the_list_of_collections_is_pythons_list or (test_the_engine_adds_each_part_of_a_recall_as_python_does and cell)'
cp "$T/frame.py" "$R/read_engine_search_state.py"
cp "$T/serve.py" "$R/read_door_serve.py"
sed -i 's/and read_door_search.commits(root) != before:/and False:/' "$R/read_door_serve.py"
run_tests redsave native/test_cell_meaning.py -k test_a_save
cp "$T/serve.py" "$R/read_door_serve.py"
run_tests green native/test_cell_meaning.py native/test_recall_parity.py native/test_query_records_parity.py -k 'cell or test_the_list_of_collections_is_pythons_list'
run_tests resident native/test_recall_parity.py native/test_vector_search_parity.py -k 'vectors_that_tell_chance or test_the_engine_ranks_by_vectors_as_python_does or test_two_copies_of_one_text'
python -m pytest -q tests/test_read_engine_settings.py tests/test_read_door_search.py >$T/door 2>&1; echo "door $?"; tail -10 $T/door |cut -c1-250
python scripts/validate-public-artifacts.py --repository >$T/privacy 2>&1; echo "privacy $?"; tail -7 $T/privacy |cut -c1-220
export CARGO_BUILD_JOBS=2
cargo build --locked --manifest-path "$M" --release >$T/release 2>&1 || { tail -30 $T/release; exit 1; }
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/release/evermatter-read
taskset -pc "$(python -c 'import os;print(",".join(map(str,sorted(os.sched_getaffinity(0))[:2])))')" $$ || :
cat >> native/test_cell_meaning.py <<'PY'

@pytest.mark.timeout(1400)
def test_scale(vault_root, engine, owners_searches, monkeypatch):
    from evermatter.collection_store import connection
    import os, hashlib, statistics
    from pathlib import Path
    from collections import Counter

    def rss(pid):
        return int(Path(f"/proc/{pid}/status").read_text().split("VmRSS:")[1].split()[0]) / 1024

    def enlarge(root, size, anchor):
        with closing(sqlite3.connect(connection.store_path(root), timeout=5)) as store, closing(sqlite3.connect(index_paths.sidecar_path(root), timeout=5)) as disk:
            def clone(table):
                fields = [r[1] for r in store.execute(f"pragma table_info({table})")]
                row = store.execute(f"select * from {table} where path=?", (anchor,)).fetchone()
                if not row:
                    print("CELL no seed", table, flush=True)
                    return lambda **kwargs: None
                original = dict(zip(fields, row))
                line = f"INSERT INTO {table} (" + ",".join(fields) + ") VALUES (" + ",".join("?" * len(fields)) + ")"
                def insert(**kwargs):
                    values = original | kwargs
                    store.execute(line, [values[f] for f in fields])
                return insert
            page, saved, manifest = map(clone, ["pages","store_pages","store_manifest"])
            n = disk.execute("select count(distinct file_path) from chunks").fetchone()[0]
            mtime = disk.execute("select file_mtime from chunks where file_path=?", (anchor,)).fetchone()[0]
            rng = random.Random(381)
            with store, disk:
                for at in range(n, size, 48):
                    nums = range(at, min(at+48,size))
                    texts = [" ".join(rng.choices(WORDS[:9],k=20)) + f" {i}" for i in nums]
                    vecs = embeddings.embed_texts(texts, is_query=False)
                    for i,text,vec in zip(nums,texts,vecs):
                        title = f"Reading {i}"
                        path = f"{INSIGHTS}/{title}.md"
                        body = f"---\ntype: insight\ntitle: {title}\n---\n\n# {title}\n\n{text}\n".encode()
                        sha = hashlib.sha256(body).hexdigest()
                        page(path=path,title=title,content_hash=sha)
                        saved(path=path,body=body,sha256=sha,size=len(body),frontmatter_json=json.dumps(dict(type="insight",title=title)))
                        manifest(path=path,sha256=sha,size=len(body))
                        disk.execute("insert into chunks values(?,0,?,?,?)",(path,text,vec.tobytes(),mtime))
                        disk.execute("insert into store_page_vectors(file_path,sha256,revision) values(?,?,1)", (path,sha))
            print("CELL scale", size, disk.execute("select count(distinct file_path), count(*) from chunks").fetchone(), flush=True)

    async def scenario(client, reader, log):
        root = vault_root
        anchor = next(iter(pages()))
        await prepare(client,root,{anchor:pages()[anchor][:350]})
        assert (await asyncio.to_thread(engine_search,reader,root,{"query":"lantern"})).served
        queries = [{"query": f"lantern pilot {n}", "limit": 5} for n in range(40)]
        for size in (500,10000,30000):
            await asyncio.to_thread(enlarge,root,size,anchor)
            measured = {"rust":[], "python":[]}
            peaks = {"rust": [],"python":[]}
            fall = Counter()
            wrong = equal = 0
            for i,args in enumerate([queries[0],*queries]):
                for which in (["rust","python"] if i%2 else ["python","rust"]):
                    start = time.perf_counter()
                    if which == "rust":
                        got = await asyncio.to_thread(engine_search,reader,root,args)
                    else:
                        want = await python_search(client,args)
                    elapsed = 1000*(time.perf_counter() - start)
                    if i:
                        peaks[which].append((rss(os.getpid()),rss(engine[0].pid)))
                        if which == "python" or got.served:
                            measured[which].append(elapsed)
                if i:
                    if not got.served:
                        fall[got.reason] += 1
                    elif json.dumps(got.reply) != json.dumps(want):
                        wrong += 1
                        if wrong == 1: print("CELL diff",str(got.reply)[:350],str(want)[:350])
                    elif want.get("hits"):
                        equal += 1
            for which, times in measured.items():
                print("CELL", size, which, "n",len(times),"median/p95/max", *(round(float(x),2) for x in np.percentile(times or [np.nan],[50,95,100])), "peak sampled RSS worker/engine/combined MiB", *(round(max(func(v) for v in peaks[which]),1) for func in (lambda v:v[0],lambda v:v[1],sum)), "fallback",fall, "wrong",wrong,"equal nonempty",equal, flush=True)
    with cell(vault_root,engine,monkeypatch,embedding_index.EmbeddingIndex.DISK_BLOCK_ROWS):
        owners_searches(scenario)
PY
run_tests scale native/test_cell_meaning.py -k test_scale
cat > "$T/scan.py" <<'PY'
import os, random, resource, sys, time, sqlite3
from pathlib import Path
import numpy as np
from evermatter import embedding_index, recall_space, cloud_cell
n = int(sys.argv[1])
root = Path(os.environ["T"])
p = root / str(n)
cloud_cell.resource_policy = lambda env=None: "service-v1"
if sys.argv[2]=="fill":
    from evermatter import embeddings,embedding_backend
    from test_vector_search_parity import WORDS,MODEL,WIDTH,install_encoder
    import pytest
    patch = pytest.MonkeyPatch()
    install_encoder(root / ("model"+str(n)),patch)
    patch.setenv(embedding_backend.BACKEND_ENV,embedding_backend.ONNX)
    patch.setenv("EVERMATTER_CPU_THREADS","2")
    rng = random.Random(7731)
    with sqlite3.connect(p) as c:
        c.executescript("create table meta(key text primary key,value); insert into meta values('generation',1); create table chunks(file_path text, chunk_idx integer,chunk_text text,vector blob,file_mtime real, primary key(file_path,chunk_idx)); create table questions(vector blob);")
        for start in range(0,n,64):
            pages = [(" ".join(rng.choices(WORDS,k=24)) + f" {i}", i) for i in range(start,min(n,start+64))]
            rows = embeddings.embed_texts([t for t,i in pages])
            c.executemany("insert into chunks values(?,0,?,?,1)",((f"Page {i}.md", t, v.tobytes()) for (t,i),v in zip(pages,rows)))
        recall_space.write_identity(c,recall_space.SpaceIdentity(MODEL,"same",WIDTH))
        for i in range(41):
            c.execute("insert into questions values(?)",(embeddings.embed_texts([f"lantern rope {i}"],is_query=True)[0].tobytes(),))
else:
    class Fixture(embedding_index.EmbeddingIndex):
        def _connect(self):
            return sqlite3.connect(p)
    index=Fixture(root,path=p)
    with sqlite3.connect(p) as c:
        qs=[np.frombuffer(r[0],np.float32) for r in c.execute("select vector from questions")]
    times=[]
    with open(str(p)+".ref","w") as out:
        for q in qs:
            now=time.perf_counter()
            top=index._disk_score([q],50,admits=lambda _:True)[0]
            times.append(1000*(time.perf_counter()-now))
            print("|".join(r[0] for r in top),file=out)
    print("CELL scan python",n,len(times)-1,"ms median/p95/max",np.percentile(times[1:],[50,95,100]),"peak MiB",resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024, "block",index.DISK_BLOCK_ROWS)
PY
cat >> native/read-engine/src/search/disk.rs <<'RS'
#[test]
fn cloud_scan() {
    use std::time::{Instant,Duration};
    let path=std::env::var("SCAN").unwrap();
    let db=Connection::open(&path).unwrap();
    let mut stmt=db.prepare("select vector from questions").unwrap();
    let qs: Vec<Vec<u8>>=stmt.query_map([],|row|row.get(0)).unwrap().collect::<Result<_,_>>().unwrap();
    let mut times=vec![];
    let (mut handed,mut wrong)=(0,0);
    for (q,wanted) in qs.iter().zip(std::fs::read_to_string(format!("{path}.ref")).unwrap().lines()) {
        let q: Vec<f32>=q.as_chunks::<4>().0.iter().map(|b|f32::from_le_bytes(*b)).collect();
        let control=Control::until(Instant::now()+Duration::from_secs(30));
        let now=Instant::now();
        let tx=db.unchecked_transaction().unwrap();
        let got=nearest(&tx,&q,std::env::var("ROWS").unwrap().parse().unwrap(),50,&control,|_|Ok(true));
        tx.rollback().unwrap();
        times.push(now.elapsed().as_secs_f64()*1000.0);
        match got {
            Err(Reason::VectorLane)=>handed+=1,
            Ok(hits)=> if hits.iter().map(|r|&*r.path).collect::<Vec<_>>().join("|")!=wanted { wrong+=1; },
            _=>panic!()
        }
    }
    times.remove(0);
    times.sort_by(f64::total_cmp);
    let status=std::fs::read_to_string("/proc/self/status").unwrap();
    println!("CELL scan rust {} {} ms median/p95/max {:.2} {:.2} {:.2} {} handed={} order_diffs={}",path,times.len(),(times[19]+times[20])/2., times[37],times[39],status.lines().find(|l|l.starts_with("VmHWM")).unwrap(),handed,wrong);
}
RS
export ROWS=$(python -c 'from evermatter.embedding_index import EmbeddingIndex; print(EmbeddingIndex.DISK_BLOCK_ROWS)' | tail -1)
for n in 500 10000 30000; do
  python "$T/scan.py" $n fill >$T/fill 2>&1 || { tail -10 $T/fill; break; }
  python "$T/scan.py" $n time >$T/sc 2>&1 || { tail -10 $T/sc; break; }; tail -2 $T/sc
  SCAN=$T/$n cargo test --locked --release --manifest-path $M cloud_scan -- --nocapture >$T/cscan 2>&1 || { tail -25 $T/cscan; break; }
  grep 'CELL scan' $T/cscan
done

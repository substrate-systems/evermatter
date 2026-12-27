set -eu
export CARGO_TARGET_DIR="$T/target" EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
"$EVERMATTER_READ_ENGINE_BINARY" --version
python scripts/validate-public-artifacts.py --repository
export BASE="$T/base"
mkdir -p "$BASE"
git archive HEAD^ src/evermatter | tar -xf - -C "$BASE"
export TMPDIR=$(mktemp -d /tmp/read-tests.XXXXXX)
cpus=$(python -c 'import os;print(",".join(map(str,sorted(os.sched_getaffinity(0))[:2])))')
cell=(bwrap --unshare-user --uid 10001 --gid 10001 --unshare-net --ro-bind / / --dev /dev --proc /proc --bind /tmp /tmp --cap-drop ALL taskset -c "$cpus")
limit=(systemd-run --user --scope --quiet -p MemoryMax=3G -p CPUQuota=200%)
if "${limit[@]}" true; then cell=("${limit[@]}" "${cell[@]}"); else echo "No delegated memory control"; fi
"${cell[@]}" id
code=0
python -m pytest -q --tb=short tests/test_read_gate.py tests/test_read_engine_gate.py tests/test_read_door*.py tests/test_cloud_cell.py tests/test_session_emission.py tests/test_container_distribution.py tests/test_ci_reliability_contract.py || code=1
"${cell[@]}" python -m pytest -q -p no:cacheprovider -s -p conftest --tb=short -rfEs native/test_cell_read_engine.py || code=1
cat > "$TMPDIR/load.py" <<'PY'
import os,sys,time,threading,tempfile,shutil
from collections import Counter
from pathlib import Path
from test_cell_read_engine import Cell,PAGE
from evermatter import read_engine_client
T=Path(os.environ["TMPDIR"])
binary=Path(os.environ["EVERMATTER_READ_ENGINE_BINARY"])
def pss(pid):
    return int(next(line.split()[1] for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines() if line.startswith("Pss:")))
def diag(c):
    try:
        print("OBS readiness",c.http.get(c.health).status_code, c.http.get(c.health).text[-900:])
        pid=c.child()
        if pid:
            cmd=Path(f"/proc/{pid}/cmdline").read_bytes().decode().split("\0")
            print("OBS engine",read_engine_client.probe(cmd[cmd.index("--socket")+1])["counters"])
    except Exception as e: print("WHY diag",type(e).__name__)
def load(c,n):
    pid=c.child(); assert pid
    worker=c.worker.pid
    def sample():
        pair=pss(worker),pss(pid)
        return (*pair,sum(pair))
    for p in (worker,pid):
        print("HOST",n,p,*(line for line in Path(f"/proc/{p}/status").read_text().splitlines() if line.startswith(("Uid:","Gid:","CapEff:","Seccomp:","Cpus_allowed_list:"))))
    time.sleep(2)
    samples=[sample()]
    stop=threading.Event()
    def watch():
        while not stop.wait(.1):
            try: samples.append(sample())
            except OSError: return
    thread=threading.Thread(target=watch,daemon=True);thread.start()
    counts=Counter()
    try:
        for i in range(12):
            for name,args in [("read_page",{"page":PAGE}),("query_records",{"collection":"Publications ledger"})]+([("search_memory",{"query":"station"}),("recall_context",{"turn":"Tell me about high water."})] if i%3==0 else []):
                try:
                    reply={"body":c.read()} if name=="read_page" else c.call(name,args)
                    ok="error" not in reply and (name!="read_page" or "High water" in str(reply)) and (name!="query_records" or "quarterly-note" in str(reply))
                    counts[(name,c.implementation(),ok)]+=1
                    if name in ("read_page","query_records"):print("PART",n,i,name,c.why(),"total",c.row().get("total_ms"),flush=True)
                    if not ok and i==0:print("WHY",name,str(reply)[:320])
                except Exception as e:
                    counts[(name,type(e).__name__,False)]+=1
                    if i==0:print("WHY",name,str(e)[:320])
        print("PROOF mixed",n,dict(counts))
        diag(c)
        return counts
    finally:
        stop.set();thread.join()
        samples.append(sample())
        print("PSS KiB worker engine sum",n,"rest",samples[0],"last",samples[-1],"max",tuple(map(max,zip(*samples))),"samples",len(samples))
def drill(n):
    root=Path(tempfile.mkdtemp(dir=T))
    try:
        c=Cell(root,binary,n)
        link=c.binary
        link.unlink()
        c.env["PYTHONPATH"]=str(Path(os.environ["BASE"])/"src")
        with c.serving(None):
            expected=c.read();print("PROOF old",n,c.child(),c.implementation())
            c.query()
        link.symlink_to(binary)
        del c.env["PYTHONPATH"]
        with c.serving("on"):
            counts=load(c,n)
        link.unlink()
        c.env["PYTHONPATH"]=str(Path(os.environ["BASE"])/"src")
        with c.serving(None):
            assert c.child() is None and c.read()==expected
            c.query()
            print("PROOF rollback",n,c.implementation())
        assert counts=={("read_page","core",True):12,("query_records","core",True):12,("search_memory","python",True):4,("recall_context","python",True):4},counts
    finally:
        shutil.rmtree(root,ignore_errors=True)
drill(int(sys.argv[1]))
PY
for pages in 500 10000; do
    "${cell[@]}" python -u "$TMPDIR/load.py" "$pages" || code=1
done
# The repair's own test must fail when only the repair is taken out.
sed -i 's/with foreground_priority.request_foreground(), state_paths.resolution_scope():/with nullcontext():/' src/evermatter/read_door_serve.py
git diff --stat
if python -m pytest -q --tb=short tests/test_read_door_serve.py -k bulk_work; then echo "NOT RED"; code=1; else echo "RED WITHOUT THE REPAIR"; fi
git checkout -q -- src/evermatter/read_door_serve.py
# The compiler that the crate declares must build it too.
declared=$(sed -n 's/^rust-version = "\(.*\)"/\1/p' native/read-engine/Cargo.toml)
if command -v rustup > /dev/null; then
    began=$SECONDS
    if rustup toolchain install "$declared" --profile minimal > "$T/rustup.log" 2>&1; then
        echo "TOOLCHAIN $declared in $((SECONDS - began)) s"; began=$SECONDS
        if cargo "+$declared" check --locked --manifest-path native/read-engine/Cargo.toml > "$T/declared.log" 2>&1; then echo "DECLARED RUST $declared BUILDS in $((SECONDS - began)) s"; else echo "DECLARED RUST $declared FAILS"; tail -30 "$T/declared.log"; code=1; fi
    else echo "DECLARED RUST not checked"; tail -3 "$T/rustup.log"; fi
else echo "DECLARED RUST not checked: no rustup"; fi
exit "$code"

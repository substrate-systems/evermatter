git reset -q --soft HEAD^
git update-index --refresh || exit 1
echo "patched: $(git diff --cached --stat | tail -1)"
export T=$(mktemp -d /tmp/lane-cell-engine.XXXXXX) RED=; export TMPDIR=$T
export CARGO_TARGET_DIR=$PWD/native/read-engine/target PYTHONPATH=$PWD/src:$PWD/tests:$PWD/benchmarks:$PWD/native
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
ulimit -Sn 8192 || true
echo "HOST CAPABILITIES"; id; uname -m; grep -E '^(CapEff|NoNewPrivs|Seccomp|Cpus_allowed_list):' /proc/self/status
for f in cpu.max memory.max memory.swap.max; do cat "/sys/fs/cgroup/$f"; done
if [ -w /sys/fs/cgroup ]; then echo "cgroup root writable"; else echo "cgroup root read only"; fi
command -v bwrap || echo "no bwrap"
export CPUS=$(python -c 'import os;print(",".join(map(str,sorted(os.sched_getaffinity(0))[:2])))')
ISO=""
SANDBOX="bwrap --unshare-user --uid 10001 --gid 10001 --unshare-net --ro-bind / / --dev /dev --proc /proc --bind /tmp /tmp --cap-drop ALL"
if command -v bwrap && $SANDBOX id; then ISO="$SANDBOX"; echo "HOST readonly root";
elif unshare --user --map-user=10001 --map-group=10001 id; then ISO="unshare --user --map-user=10001 --map-group=10001"; fi
CARGO_BUILD_JOBS=2 cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
"$EVERMATTER_READ_ENGINE_BINARY" --version || exit 1
export PYTHONDONTWRITEBYTECODE=1
python scripts/validate-public-artifacts.py --repository || { echo "RED privacy"; RED=privacy; }
git archive HEAD src/evermatter | tar -xf - -C "$T"
run_group(){
 name=$1; shift
 "$@" > "$T/$name.log" 2>&1
 code=$?; echo "$name exit=$code"
 grep -Ea '^(=+ )?[0-9]+ (passed|failed|skipped|errors?|deselected)|^(FAILED|ERROR|SKIPPED|PROOF|OBS|PSS|HOST|RED|WHY) ' "$T/$name.log" |cut -c1-350 |tail -65
 if [ "$code" != 0 ]; then tail -65 "$T/$name.log" |cut -c1-560; RED="$RED $name"; fi
}
if command -v ruff; then run_group lint ruff check $(git diff --cached --name-only HEAD -- '*.py'); fi
run_group guards python -m pytest -q -rfEs --tb=short tests/test_read_gate.py tests/test_read_engine_gate.py tests/test_read_door_serve.py tests/test_cloud_cell.py tests/test_container_distribution.py::test_dockerfile_has_a_fixed_nonroot_immutable_cloud_target tests/test_container_distribution.py::test_dockerfile_cloud_target_sets_pod_local_log_dir_and_disables_fastmcp_egress
export GROUP=""
cell_run(){
  ( if [ -n "$GROUP" ]; then echo "$BASHPID" >"$GROUP/cgroup.procs" || exit 1; fi
    exec $ISO taskset -c "$CPUS" "$@" )
  result=$?
  if [ -n "$GROUP" ]; then echo "HOST group peak"; cat "$GROUP/memory.peak"; fi
  return "$result"
}
run_group http cell_run python -m pytest -q -p no:cacheprovider -s -p conftest --tb=short -rfEs native/test_cell_read_engine.py
cat > "$T/load.py" <<'PY'
import os,sys,signal,time,threading,traceback,tempfile,shutil,json
from collections import Counter
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from test_cell_read_engine import Cell,PAGE
from evermatter import read_engine_client
T=Path(os.environ["T"])
binary=Path(os.environ["EVERMATTER_READ_ENGINE_BINARY"])
def pss(pid):
    return int(next(line.split()[1] for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines() if line.startswith("Pss:")))
def diag(c):
    try:
        print("OBS readiness",c.http.get(c.health).status_code, c.http.get(c.health).text[:320])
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
                    reply=c.call(name,args)
                    ok="error" not in reply and (name!="read_page" or "High water" in str(reply)) and (name!="query_records" or "quarterly-note" in str(reply))
                    counts[(name,c.implementation(),ok)]+=1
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
    except Exception:
        print("RED record setup failed. Probe pages separately")
        traceback.print_exc(limit=2)
        import test_cell_read_engine as tc
        tc.PREPARE="\n".join(l for l in tc.PREPARE.splitlines() if not l.lstrip().startswith("record_memory("))
        root=Path(tempfile.mkdtemp(dir=T))
        c=Cell(root,binary,n)
    try:
        link=c.binary
        link.unlink()
        c.env["PYTHONPATH"]=str(T/"src")
        with c.serving(None):
            expected=c.read();print("PROOF old",n,c.child(),c.implementation())
            print("PROOF old query",str(c.call("query_records",{"collection":"Publications ledger"}))[:310])
        link.symlink_to(binary)
        del c.env["PYTHONPATH"]
        with c.serving("on"):
            counts=load(c,n)
        if n==500 and counts["read_page","core",True]+counts["query_records","core",True]<24:
            (root/"sitecustomize.py").write_text("""
import traceback
from pathlib import Path
from evermatter import read_door_serve as ds, cell_read_engine as ce, cloud_origin as co
from evermatter.governance import principal
serve=ds.serve_cell
offer=ce.offer
def watch(*a,**kw):
    try: return serve(*a,**kw)
    except BaseException as e:
        with (Path.home()/"why").open("a") as out:
            print("WHY serve",getattr(e,"reason",None),file=out)
            traceback.print_exc(file=out)
        raise
def offer_call(*a,**kw):
    with (Path.home()/"why").open("a") as out:
        print("WHY offer",a[0].name,ce.ready(),co.current() is not None,co.matches(principal.effective_principal()),file=out)
    return offer(*a,**kw)
ds.serve_cell=watch
ce.offer=offer_call
""")
            c.env["PYTHONPATH"]=str(root)
            with c.serving("on"):
                c.read()
                c.call("query_records",{"collection":"Publications ledger"})
                if (root/"host/why").exists():
                    for l in (root/"host/why").read_text().splitlines()[-42:]:print("WHY",l[:215])
                else: print("WHY no offer")
        link.unlink()
        c.env["PYTHONPATH"]=str(T/"src")
        with c.serving(None):
            assert c.child() is None and c.read()==expected and "quarterly-note" in str(c.query())
            print("PROOF rollback",n,c.implementation())
        assert counts=={("read_page","core",True):12,("query_records","core",True):12,("search_memory","python",True):4,("recall_context","python",True):4},counts
    except BaseException:
        print("WHY logs",c.tail()[-2300:])
        raise
    finally:
        shutil.rmtree(root,ignore_errors=True)
drill(int(sys.argv[1]))
PY
run_group small cell_run python -u "$T/load.py" 500
if grep -q '^PSS ' "$T/small.log"; then run_group large cell_run python -u "$T/load.py" 10000; else RED="$RED no-large"; fi
if [ -n "$GROUP" ]; then rmdir "$GROUP"; fi
echo "RESULT failures:$RED"
[ -z "$RED" ]

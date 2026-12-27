set -eu
export DOCKER_BUILDKIT=1
df -h .
mkdir -p "$T/old" "$T/data" "$T/driver"
git archive HEAD^ .dockerignore Dockerfile src pyproject.toml uv.lock LICENSE README.md | tar -xf - -C "$T/old"
build() {
    image=$1; shift; began=$SECONDS
    if ! docker build --progress=plain --build-arg EVERMATTER_RELEASE_BUILD_TIME="$(date -u +%FT%TZ)" -t "$image" "$@" > "$T/$image.log" 2>&1; then
        tail -65 "$T/$image.log"
        return 1
    fi
    echo "BUILT $image in $((SECONDS - began)) s"
    grep -E "DONE [0-9]{2,}" "$T/$image.log" | tail -12 || true
    tail -4 "$T/$image.log"
}
# Include the runtime and all the engine layers verbatim. Omit unrelated export, media and model downloads.
sed -n '1,/^FROM cell-runtime AS cloud/p' Dockerfile > "$T/Runtime"
sed -n '/^COPY --from=cell-read-engine/p; /^RUN --mount=from=cell-read-engine/,/^ .*evermatter.__version__/p' Dockerfile > "$T/layers"
echo "USER root" >> "$T/Runtime"
cat "$T/layers" >> "$T/Runtime"
echo "USER 10001:10001" >> "$T/Runtime"
sed -n '/^# Probe the packaged child/,/^CMD /p' Dockerfile >> "$T/Runtime"
grep -c "1.101.0" "$T/Runtime"
build previous --target cell-runtime "$T/old"
if ! build candidate --target cloud .; then
    echo "Full image unavailable, testing cell runtime with all engine layers"
    build candidate --target cloud -f "$T/Runtime" .
fi
grep -m3 "1.101.0" "$T/candidate.log"
docker run --rm --entrypoint python candidate -c "import re; from evermatter import read_engine_client as c; print(\"ENGINE BUILT BY\", set(re.findall(rb\"rustc version [0-9.]+\", c.engine_binary().read_bytes())))"
cp tests/record_fixtures.py "$T/driver"
{
    echo 'import os, sys, json, time, socket, uuid, subprocess, jwt, threading, httpx, record_fixtures'
    echo 'from collections import Counter'
    echo 'from pathlib import Path'
    echo 'from contextlib import contextmanager'
    echo 'from typing import Any'
    echo 'from evermatter import cloud_cell, read_engine_client'
    echo 'from cryptography.hazmat.primitives import serialization'
    echo 'from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey'
    sed -n '/^CELL_ID =/,/^def _upload_origin/{ /^def _upload_origin/!p; }' tests/test_cloud_upload_bridge.py
    sed -n '/^HEADERS =/p; /^def free_port/,/^def _any_route/{ /^def _any_route/!p; }' native/read_door_service.py
    echo 'def make_release(*args): return Path(sys.executable)'
    sed -n '/^PAGE =/,/^def test_cell_preserves/{ /^def test_cell_preserves/!p; }' native/test_cell_read_engine.py | sed '/^        seed =/i\        if sys.argv[1] != "old": return'
    cat <<'PY'
def pss(pid):
    return int(next(line.split()[1] for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines() if line.startswith("Pss:")))
def diag(c):
    try:
        print("OBS readiness",c.http.get(c.health).status_code, c.http.get(c.health).text[:3000])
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
phase,n = sys.argv[1],int(sys.argv[2])
root=Path("/data")/str(n)
root.mkdir(exist_ok=True)
binary=read_engine_client.engine_binary()
print("HOST",phase,n,os.getuid(),os.getgid(),binary.is_file(),os.statvfs("/").f_flag & os.ST_RDONLY)
assert os.getuid()==os.getgid()==10001 and os.statvfs("/").f_flag & os.ST_RDONLY
assert binary.is_file()==(phase=="new")
assert (Path("/usr/share/doc/evermatter-core/THIRD-PARTY.txt").is_file())==(phase=="new")
c=Cell(root,binary,n)
try:
    with c.serving("on" if phase=="new" else None):
        c.check_refusals()
        if phase=="new":
            counts=load(c,n)
            assert all(ok for _,_,ok in counts) and counts[("read_page","core",True)]==12 and counts[("query_records","core",True)]>=9 and counts[("search_memory","python",True)]==4 and counts[("recall_context","python",True)]==4,counts
        else:
            assert not c.child()
            c.read()
            c.query()
            assert c.implementation()=="python"
        print("PROOF container",phase,n,"reads and denials")
except Exception:
    print(c.tail())
    raise
finally:
    for name in ("cpu.max","memory.max","memory.peak","memory/memory.limit_in_bytes","memory/memory.max_usage_in_bytes","cpu/cpu.cfs_quota_us"):
        path=Path("/sys/fs/cgroup")/name
        if path.is_file(): print("CGROUP",phase,n,name,path.read_text().strip())
PY
} > "$T/driver/boot.py"
sudo chown 10001:10001 "$T/data"
chmod -R a+rX "$T/driver"
boot() {
    docker run --rm --cpus=2 --cpuset-cpus=0,1 --memory=3g --memory-swap=3g --cap-drop=ALL --security-opt=no-new-privileges \
        --read-only --network=none --tmpfs /tmp:rw,nosuid,nodev,size=128m,mode=1777 \
        -v "$T/data:/data" -v "$T/driver:/checks:ro" -e HOME=/data/host \
        --entrypoint python "$1" -u /checks/boot.py "$2" "$3"
}
code=0
for n in 500 10000; do
    boot previous old "$n" || code=1
    boot candidate new "$n" || code=1
    boot previous back "$n" || code=1
done
exit "$code"

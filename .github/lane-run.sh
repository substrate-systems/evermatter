set -eu
export CARGO_TARGET_DIR="$T/target" EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$W/src:$W/tests:$W/native:$W/benchmarks"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/cargo.log" 2>&1 || { tail -30 "$T/cargo.log"; exit 1; }
source infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@"$OPENSPEC_VERSION" -- 2>&1 | tail -4 || true
export TMPDIR=$(mktemp -d /tmp/read-tests.XXXXXX)
cell=(bwrap --unshare-user --uid 10001 --gid 10001 --unshare-net --ro-bind / / --dev /dev --proc /proc --bind /tmp /tmp --cap-drop ALL taskset -c 0,1)
limit=(systemd-run --user --scope --quiet -p MemoryMax=3G -p CPUQuota=200%)
if "${limit[@]}" true; then cell=("${limit[@]}" "${cell[@]}"); else echo "No delegated memory control"; fi
cat > "$TMPDIR/profile_cell.py" <<'PY'
import os,sys,time,tempfile
from pathlib import Path
from test_cell_read_engine import Cell,PAGE
T=Path(os.environ["TMPDIR"]);n=int(sys.argv[1])
SAMPLER=r'''
import os,sys,threading,time,atexit
from collections import Counter
if len(sys.argv)>0 and os.environ.get("CELL_SAMPLE"):
    seen=Counter();part={};lock=threading.Lock()
    def name(f): return f.f_code.co_filename.split("/evermatter/")[-1].split("site-packages/")[-1].rsplit("/python3",1)[-1]+":"+f.f_code.co_qualname
    IDLE=("threading.py","selectors.py","queue.py","socket.py","thread.py","asyncio/","subprocess.py")
    def run():
        me=threading.get_ident()
        while True:
            time.sleep(.004)
            for ident,f in list(sys._current_frames().items()):
                if ident==me: continue
                stack=[]
                g=f
                while g is not None and len(stack)<90: stack.append(name(g)); g=g.f_back
                mine=next((i for i,s in enumerate(stack) if s.endswith("read_door_serve.py:serve_cell") or s.endswith("read_door_serve.py:_serve")),None)
                if mine is not None:
                    seen["READ all"]+=1
                    for s in dict.fromkeys(stack[:mine]): seen["READ in "+s]+=1
                    seen["READ at "+stack[0]+" < "+(stack[1] if len(stack)>1 else "")]+=1
                elif not any(x in stack[0] for x in IDLE):
                    root=[s for s in stack if ".py" in s and not any(x in s for x in IDLE)][-3:]
                    seen["OTHER "+stack[0]+" ~ "+" | ".join(root)]+=1
    def write():
        while True:
            time.sleep(1)
            with open(os.environ["CELL_SAMPLE"]+".tmp","w") as out:
                for k,v in seen.copy().most_common(260): out.write(f"{v} {k}\n")
            os.replace(os.environ["CELL_SAMPLE"]+".tmp",os.environ["CELL_SAMPLE"])
    if "--transport" in getattr(sys,"orig_argv",[]):
        threading.Thread(target=run,daemon=True).start();threading.Thread(target=write,daemon=True).start()
'''
def queries(c,tag,count=12,pause=0.0):
    out=[]
    for i in range(count):
        if pause: time.sleep(pause)
        c.read();print("PAGE",tag,i,c.row()["implementation"],round(c.row()["total_ms"]),(c.why() or {}).get("fields"),flush=True)
        c.call("query_records",{"collection":"Publications ledger"})
        r=c.row();why=c.why()
        out.append(round(r["total_ms"]))
        print("ROW",tag,i,r["implementation"],round(r["total_ms"]),why and (why["name"],why["fields"]),flush=True)
    print("TOTALS",tag,sorted(out),flush=True)
site=T/"site";site.mkdir(exist_ok=True);(site/"sitecustomize.py").write_text(SAMPLER)
c=Cell(T/f"cell{n}" if (T/f"cell{n}").mkdir() is None else T,Path(os.environ["EVERMATTER_READ_ENGINE_BINARY"]),n)
for tag,setting in (("python-fresh",None),("engine-fresh","on"),("python-again",None),("engine-again","on")):
    with c.serving(setting):
        c.read();queries(c,f"{n} {tag}");time.sleep(10);queries(c,f"{n} {tag} rested",pause=1)
        if tag.endswith("again"):
            for row in c.row()["spans"]: print("SPAN",n,tag,row)
c.env["PYTHONPATH"]=f"{site}:"+os.environ["PYTHONPATH"];c.env["CELL_SAMPLE"]=str(T/f"sample{n}")
with c.serving("on"):
    c.read();queries(c,f"{n} sampled",30);time.sleep(3)
    print((T/f"sample{n}").read_text())
PY
python -m pytest -q --tb=short tests/test_read_door_serve.py || echo "TESTS FAILED"
sed -i 's/with foreground_priority.request_foreground(), state_paths.resolution_scope():/with nullcontext():/' src/evermatter/read_door_serve.py; git diff --stat
python -m pytest -q --tb=line tests/test_read_door_serve.py -k bulk_work && echo "NOT RED" || echo "RED WITHOUT THE REPAIR"
git checkout -q HEAD -- src/evermatter/read_door_serve.py
for pages in 10000; do "${cell[@]}" python -u "$TMPDIR/profile_cell.py" "$pages" || echo "FAILED $pages"; done

cd "$W"
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"; restic version || exit 1
sed -i -E "s/^version = \"[0-9.]+\"/version = \"0.266.0\"/" pyproject.toml; grep -m1 "^version" pyproject.toml; uv build --wheel --out-dir $T/dist > $T/build.log 2>&1 || { tail -20 $T/build.log; exit 1; }
WHL=$(ls $T/dist/*.whl); SHA=$(git rev-parse HEAD)
export XDG_RUNTIME_DIR=/run/user/$(id -u) DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus
loginctl enable-linger "$USER" 2>/dev/null; systemctl --user is-system-running; systemctl --user show-environment | head -3
B=$HOME/mr; mkdir -p -m 700 $B $B/{managed,logs,lease,cwd,state,backup,coord,conf}; cd $B/cwd
for w in launcher worker; do uv venv -q --python 3.13 $B/$w && uv pip install -q --python $B/$w/bin/python "evermatter==0.265.0" || exit 1; done
OLD=$B/worker/bin/python; TOKW=$(openssl rand -hex 24); TOKO=$(openssl rand -hex 24)
cat > $B/conf/service.env <<X
EVERMATTER_VAULT_PATH=$B/vault
EVERMATTER_STATE_ROOT=$B/state
EVERMATTER_LOG_DIR=$B/logs
EVERMATTER_WRITER_LEASE_STATE_DIR=$B/lease
EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host
EVERMATTER_WRITER_LEASE_URL=http://127.0.0.1:8770
EVERMATTER_WRITER_LEASE_VAULT_ID=main
EVERMATTER_WRITER_LEASE_REPLICA_ID=local
EVERMATTER_WRITER_LEASE_TOKEN=$TOKW
EVERMATTER_DISABLE_EMBEDDINGS=1
EVERMATTER_DISABLE_MEDIA_EXTRACTION=1
EVERMATTER_DISABLE_CLIP=1
EVERMATTER_ASR_PREWARM=0
EVERMATTER_REST_API_KEY=$(openssl rand -hex 32)
EVERMATTER_LOCAL_PORT=8766
EVERMATTER_GITHUB_USER_ID=1
EVERMATTER_GITHUB_USERNAME=rehearsal
EVERMATTER_JWT_SIGNING_KEY=$(openssl rand -hex 32)
EVERMATTER_VAULT_BACKUP_CONFIG=$B/backup/config.json
PATH=$PATH
X
echo "EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN=$TOKO" > $B/conf/operator.env
printf 'EVERMATTER_LEASE_COORDINATOR_TOKEN=%s\nEVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN=%s\n' $TOKW $TOKO > $B/conf/coord.env
openssl rand -hex 32 > $B/backup/password; echo "{\"vaults\":{\"$B/vault\":{\"repository\":\"$B/backup/repository\",\"password_file\":\"$B/backup/password\"}}}" > $B/backup/config.json; chmod 600 $B/conf/* $B/backup/*
withenv(){ ( set -a; . $B/conf/service.env; set +a; cd $B/cwd; "$@" ); }
asowner(){ ( set -a; . $B/conf/service.env; . $B/conf/operator.env; set +a; cd $B/cwd; "$@" ); }
withenv $OLD -m evermatter init --vault $B/vault --layout nested 2>&1 | tail -3
$OLD - <<P
import sys; from pathlib import Path; sys.path.insert(0,"$W/scripts"); import synth_vault
print("pages", len(synth_vault.gen_dense_vault(Path("$B/vault"),400,links_per_note=5,sources=4,relations=True,ids=True)))
P
sed -e "s|__VENV_PYTHON__|$OLD|;s|__COORDINATOR_ENV_FILE__|$B/conf/coord.env|;s|__COORDINATOR_STATE_DIRECTORY__|$B/coord|;s|__PORT__|8770|;s|__COORDINATOR_DATABASE__|$B/coord/lease.sqlite|" "$W/scripts/exomem-lease-coordinator.service" > $B/conf/exomem-lease-coordinator.service
cat > $B/conf/exomem.service <<X
[Unit]
Description=rehearsal
[Service]
Type=simple
EnvironmentFile=$B/conf/service.env
WorkingDirectory=$B/cwd
ExecStart="$B/launcher/bin/python" -m exomem.service_manager serve --runtime-dir "$B/managed" --worker-python "$B/worker/bin/python" --host 127.0.0.1 --port 8765 --unit-name exomem.service
Restart=always
RestartSec=5
KillMode=control-group
SendSIGKILL=yes
TimeoutStopSec=30
X
systemctl --user link $B/conf/exomem-lease-coordinator.service $B/conf/exomem.service; systemctl --user start exomem-lease-coordinator
withenv $OLD -m evermatter auth issue-local --client rehearsal --output $B/token | cut -c1-120
ready(){ for i in $(seq 1 150); do [ "$(curl -s -o /dev/null -w '%{http_code}' -m 5 http://127.0.0.1:8765/health/ready)" = 200 ] && { echo "$1 ready after ${i}x2s"; return 0; }; sleep 2; done; echo "$1 NOT READY"; curl -s -m 5 http://127.0.0.1:8765/health/ready | cut -c1-800; journalctl --user -u exomem -n 40 --no-pager | cut -c1-300; return 1; }
cat > $B/ask.py <<'P'
import json,sys,time,urllib.request
def call(name,args):
    b=json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":args}}).encode()
    q=urllib.request.Request("http://127.0.0.1:8766/mcp",b,{"authorization":"Bearer "+open(sys.argv[1]).read().strip(),"content-type":"application/json","accept":"application/json, text/event-stream"})
    t=urllib.request.urlopen(q,timeout=120).read().decode(); return json.loads(t[t.index("{"):]).get("result",{})
def settled(r):
    """Follow a save that was set aside to its end; its last state and the seconds that it took."""
    d=r.get("structuredContent") or {}
    if d.get("state")!="queued": return None
    ref=d["queued_write"]["ref"]; t0=time.monotonic(); s=""
    while time.monotonic()-t0<180:
        s=json.dumps(call("inspect_memory",{"operation":"review.queued_write","arguments":{"ref":ref}})).replace("\\","").replace(" ","")
        if '"state":"applied"' in s: return "applied",round(time.monotonic()-t0,1)
        if '"state":"failed"' in s or '"isError":true' in s: break
        time.sleep(0.5)
    return "NOT APPLIED "+s[:900],round(time.monotonic()-t0,1)
if sys.argv[2].startswith("round:"):
    n=sys.argv[2][6:]; lost=0
    for name,a in (("add_record",{"collection":"Drying batches","item":{"batch":"Batch "+n,"dried_on":"2026-11-23"},"why":"A batch the person reported."}),
                   ("add_plan_item",{"collection":"Delivery plan","item":{"title":"Plan "+n},"why":"Capture the work"}),
                   ("save_episode",{"subject":"Rehearsal "+n,"summary":"Disposable recap of "+n,"worked_on":["Checked shelf "+n]})):
        t0=time.monotonic(); r=call(name,a); took=round(time.monotonic()-t0,1); end=settled(r); bad=r.get("isError") or (end and end[0]!="applied"); lost+=bool(bad)
        print("ROUND",n,name,f"answer after {took}s","REFUSED "+json.dumps(r)[:600] if r.get("isError") else "at once" if end is None else f"set aside, {end[0]} after {end[1]}s more")
    for tool,c,w in (("query_records","Drying batches","Batch "+n),("query_plan_items","Delivery plan","Plan "+n)):
        ok=w in json.dumps(call(tool,{"collection":c})); lost+=not ok; print("ROUND",n,tool,"OK" if ok else "MISSING")
    sys.exit(lost)
step=sys.argv[2]; bad=0; order=["files","moved","back","again"]; seen=order[:order.index(step)+1]
sys.path.insert(0,sys.argv[3]+"/tests")
def do(n,a,test,label=""):
    global bad
    try: r=call(n,a); s=json.dumps(r); ok=not r.get("isError") and '\\"error\\":{' not in s and test(s)
    except Exception as e: ok=False; s=repr(e)
    end=settled(r) if ok else None
    if end: label+=f" set aside, {end[0]} after {end[1]}s"; ok=end[0]=="applied"
    bad+=not ok; print(step,n,label,"OK" if ok else "FAILED "+s[:900])
if step=="files":
    from lifecycle_fixtures import PLANNING_PATH
    do("manage_memory",{"operation":"plans.create","arguments":{"manifest_path":PLANNING_PATH,"manifest_text":open(sys.argv[4]).read(),"why":"Plan the delivery","scaffold":True}},lambda s:True)
rec={"collection":"Drying batches","item":{"batch":"Batch "+step,"dried_on":"2026-11-23"},"why":"A batch the person reported."}
if step=="files": rec["new_collection"]={"natural_key":["batch"]}
do("add_record",rec,lambda s:True)
do("add_plan_item",{"collection":"Delivery plan","item":{"title":"Plan "+step},"why":"Capture the work"},lambda s:True)
do("save_episode",{"subject":"Rehearsal "+step,"summary":"Disposable recap of "+step,"worked_on":["Checked the marmalade shelf in step "+step]},lambda s:"ep-" in s or "queued-write/" in s)
do("query_records",{"collection":"Drying batches"},lambda s:all("Batch "+x in s for x in seen),"all earlier rows")
do("query_plan_items",{"collection":"Delivery plan"},lambda s:all("Plan "+x in s for x in seen),"all earlier rows")
import time
for i in range(20):
    try: s=json.dumps(call("search_memory",{"query":"marmalade shelf "+step}))
    except Exception as e: s=repr(e)
    if "ehearsal" in s: break
    time.sleep(3)
do("search_memory",{"query":"marmalade shelf "+step},lambda s:"ehearsal" in s,f"found after {i*3}s")
sys.exit(bad)
P
"$W/.venv/bin/python" - > $B/plan.md <<P || python - > $B/plan.md <<Q
import sys; sys.path[:0]=["$W/tests","$W/src"]
import lifecycle_fixtures as f; print(f.planning_manifest(),end="")
P
import sys; sys.path[:0]=["$W/tests","$W/src"]
import lifecycle_fixtures as f; print(f.planning_manifest(),end="")
Q
wc -l $B/plan.md
F=0; ask(){ $OLD $B/ask.py $B/token $1 $W $B/plan.md || F=1; }
rounds(){ for r in 1 2 3 4; do systemctl --user stop exomem; systemctl --user start exomem; ready "$1 $r" || { F=1; return; }; $OLD $B/ask.py $B/token "round:$1 $r" || F=1; done; }
mode(){ asowner $1 -m evermatter store-mode status --vault $B/vault 2>&1 | cut -c1-1500 | head -4; }
hash(){ ( cd $B/vault; find . -name '*.md' -path '*Notes*' -type f | sort | xargs -d '\n' sha256sum | sha256sum | cut -c1-16; find . -name '*.md' -type f | wc -l ); }
echo "== 1 released version, files"; systemctl --user start exomem; ready files || exit 1; ask files; mode $OLD
echo "== backup"; withenv $OLD -m evermatter backup run --init-repository 2>&1 | tail -4 | cut -c1-300; echo "notes: $(hash | tr '\n' ' ')"
echo "== 2 managed upgrade to the new package"; withenv $B/launcher/bin/python -m evermatter.service_upgrade --runtime-dir $B/managed --wheel $WHL --source-revision $SHA --profile lean > $T/up.json 2>&1; echo "upgrade rc=$?"
$OLD - <<P
import json,re
t=open("$T/up.json").read(); d=json.JSONDecoder(); k=0
def walk(v):
    if isinstance(v,dict):
        for n,x in v.items():
            if n in("vault_store","migration") and x: print(n, json.dumps(x)[:2500])
            elif not(n=="vault_store"): walk(x)
while (k:=t.find("{",k))>=0:
    try: v,k=d.raw_decode(t,k); walk(v)
    except ValueError: k+=1
P
NEW=$($OLD -c "import json;print(json.load(open('$B/managed/active.json'))['python'])" 2>/dev/null || ls -d $B/managed/releases/*/bin/python | tail -1); echo "new python: $($NEW -c 'from importlib.metadata import version;print(version("evermatter"))')"
ready moved || exit 1; mode $NEW; ask moved; echo "notes: $(hash | tr '\n' ' ')"
echo "== 3 rollback"; systemctl --user stop exomem; sleep 35; asowner $NEW -m evermatter store-mode rollback --vault $B/vault --apply --export-to $B/export --why 'rehearsal' 2>&1 | tail -c 1200; mode $NEW
systemctl --user start exomem; ready back || exit 1; ask back; rounds infiles; echo "notes: $(hash | tr '\n' ' ')"
echo "== 4 second move"; withenv $NEW -m evermatter backup run 2>&1 | tail -3 | cut -c1-300; systemctl --user stop exomem; sleep 35; asowner $NEW -m evermatter store-mode migrate --vault $B/vault --apply --why 'the owner moves this vault' 2>&1 | tail -c 1200; mode $NEW
systemctl --user start exomem; ready again || exit 1; ask again; rounds instore; echo "notes: $(hash | tr '\n' ' ')"
echo "== RESULT $([ $F = 0 ] && echo all calls passed || echo SOME CALLS FAILED)"; exit $F

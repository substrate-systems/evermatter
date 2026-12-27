cd "$W"
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"; restic version || exit 1
sed -i 's/^version = "0.262.0"/version = "0.263.0"/' pyproject.toml; uv build --wheel --out-dir $T/dist > $T/build.log 2>&1 || { tail -20 $T/build.log; exit 1; }
WHL=$(ls $T/dist/*.whl); SHA=$(git rev-parse HEAD)
export XDG_RUNTIME_DIR=/run/user/$(id -u) DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus
loginctl enable-linger "$USER" 2>/dev/null; systemctl --user is-system-running; systemctl --user show-environment | head -3
B=$HOME/mr; mkdir -p -m 700 $B $B/{managed,logs,lease,cwd,state,backup,coord,conf}; cd $B/cwd
for w in launcher worker; do uv venv -q --python 3.13 $B/$w && uv pip install -q --python $B/$w/bin/python "evermatter==0.262.0" || exit 1; done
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
import json,sys,urllib.request
def call(name,args):
    b=json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":args}}).encode()
    q=urllib.request.Request("http://127.0.0.1:8766/mcp",b,{"authorization":"Bearer "+open(sys.argv[1]).read().strip(),"content-type":"application/json","accept":"application/json, text/event-stream"})
    t=urllib.request.urlopen(q,timeout=120).read().decode(); return json.loads(t[t.index("{"):]).get("result",{})
step=sys.argv[2]; bad=0
for n,a,want in [("save_episode",{"subject":f"Step {step}","summary":f"Disposable page of step {step}."},"ep-"),
  ("add_plan_item",{"title":f"Plan {step}","kind":"outcome","status":"planned"},f"Plan {step}"),
  ("query_plan_items",{},"Plan "),("search_memory",{"query":"Disposable page of step"},"tep ")]:
    try: r=call(n,a); s=json.dumps(r); ok=not r.get("isError") and want in s
    except Exception as e: ok=False; s=repr(e)
    bad+=not ok; print(step,n,"OK" if ok else "FAILED "+s[:700], "plans:"+str(sum(f"Plan {x}" in s for x in ("files","moved","back","again"))) if n=="query_plan_items" else "")
sys.exit(bad)
P
F=0; ask(){ $OLD $B/ask.py $B/token $1 || F=1; }
mode(){ asowner $1 -m evermatter store-mode status --vault $B/vault 2>&1 | grep -iE '"?mode|pages|rolled|Error|refus' | head -6 | cut -c1-200; }
hash(){ ( cd $B/vault; find . -name '*.md' -path '*Notes*' -type f | sort | xargs -d '\n' sha256sum | sha256sum | cut -c1-16; find . -name '*.md' -type f | wc -l ); }
echo "== 1 released version, files"; systemctl --user start exomem; ready files || exit 1; ask files; mode $OLD
echo "== backup"; withenv $OLD -m evermatter backup run --init-repository 2>&1 | tail -4 | cut -c1-300; echo "notes: $(hash | tr '\n' ' ')"
echo "== 2 managed upgrade to the new package"; withenv $B/launcher/bin/python -m evermatter.service_upgrade --runtime-dir $B/managed --wheel $WHL --source-revision $SHA --profile lean > $T/up.json 2>&1; echo "upgrade rc=$?"
$OLD - <<P
import json; t=open("$T/up.json").read()
try:
    d=json.loads(t[t.index("{"):])
    def walk(v,p=""):
        if isinstance(v,dict):
            for k,x in v.items():
                if k in("vault_store","collections","outcome"): print(p+k, json.dumps(x)[:1500])
                else: walk(x,p+k+".")
    walk(d); print("version",(d.get("active") or {}).get("version"),"phase",d.get("phase"))
except Exception as e: print("unreadable",e,t[-2500:])
P
NEW=$($OLD -c "import json;print(json.load(open('$B/managed/active.json'))['python'])" 2>/dev/null || ls -d $B/managed/releases/*/bin/python | tail -1); echo "new python: $($NEW -c 'from importlib.metadata import version;print(version("evermatter"))')"
ready moved || exit 1; mode $NEW; ask moved; echo "notes: $(hash | tr '\n' ' ')"
echo "== 3 rollback"; systemctl --user stop exomem; sleep 35; asowner $NEW -m evermatter store-mode rollback --vault $B/vault --apply --export-to $B/export --why 'rehearsal' 2>&1 | tail -c 1200; mode $NEW
systemctl --user start exomem; ready back || exit 1; ask back; echo "notes: $(hash | tr '\n' ' ')"
echo "== 4 second move"; withenv $NEW -m evermatter backup run 2>&1 | tail -3 | cut -c1-300; systemctl --user stop exomem; sleep 35; asowner $NEW -m evermatter store-mode migrate --vault $B/vault --apply --why 'the owner moves this vault' 2>&1 | tail -c 1200; mode $NEW
systemctl --user start exomem; ready again || exit 1; ask again; echo "notes: $(hash | tr '\n' ' ')"
echo "== RESULT $([ $F = 0 ] && echo all calls passed || echo SOME CALLS FAILED)"; exit $F

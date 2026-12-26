set -u
# Memory of a cell while cell-init moves its vault to the store and back. The report stays inside the sealed log.
sed -i 's/"c": {"stack": 35, "build": 10, "vault": 25, "cell_init_full": 30, "cell_init_125m": 15, "job_memory": 20}/"c": {"stack": 5, "build": 25, "vault": 60, "cell_init_full": 60, "cell_init_125m": 45, "job_memory": 40}/' infra/cloud-rehearsal/src/cloud_rehearsal/store_measure.py
grep -n '"c": {' infra/cloud-rehearsal/src/cloud_rehearsal/store_measure.py
df -h / | tail -1
age-keygen -o "$T/key" 2> "$T/pub"
to=$(grep -o 'age1[0-9a-z]*' "$T/pub" | head -1)
cd infra/cloud-rehearsal
timeout 165m uv run --frozen exomem-cloud-rehearsal store-mode-measure --job c --report-recipient "$to" --report "$T/c.age" --pages 20000 --small-pages 6500 2>&1 | tail -60
echo "HARNESS EXIT ${PIPESTATUS[0]}"
age -d -i "$T/key" -o "$T/c.json" "$T/c.age" && python3 -I - "$T/c.json" <<'PY'
import json, sys
def slim(v, d=0):
    if isinstance(v, dict): return {k: slim(x, d+1) for k, x in v.items()}
    if isinstance(v, list): return v[:6] if len(v) > 12 else [slim(x, d+1) for x in v]
    return v[:300] if isinstance(v, str) else v
r = json.load(open(sys.argv[1]))
for k in r: print(k.upper(), json.dumps(slim(r[k]))[:3500])
PY
df -h / | tail -1
echo FINISHED

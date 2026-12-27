set -u; cd "$W"
export EVERMATTER_DISABLE_EMBEDDINGS=1; ulimit -Sn 8192 || true
git fetch -q --depth 40 origin c777295b02a8f289f3ec1bcba20603d173f047a8 c25059d80aeb57c260ae56ddee23173d183278e7 || exit 1
cat > $T/as_caller.py <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, str(Path("scripts").resolve()))
import semantic_write_latency as script
from evermatter.governance.principal import owner_principal, request_scope
inner = script._immediate_reads
def reads(*args):
    with request_scope(owner_principal(surface="mcp")):
        return inner(*args)
if sys.argv[1] == "owner":
    script._immediate_reads = reads
raise SystemExit(script.main(["--sizes", "8000", "--attempts", "1"]))
PY
for sha in c25059d80aeb57c260ae56ddee23173d183278e7 c777295b02a8f289f3ec1bcba20603d173f047a8; do git worktree add -q --detach $T/$sha $sha || exit 1; done
for round in 1 2 3; do for who in owner unbound; do for sha in c25059d80aeb57c260ae56ddee23173d183278e7 c777295b02a8f289f3ec1bcba20603d173f047a8; do
  ( cd $T/$sha && TMPDIR=$T PYTHONPATH=src timeout 420 python $T/as_caller.py $who > $T/out.txt 2> $T/err.txt )
  python - "$round" "$who" "$sha" "$T/out.txt" <<'PY' || tail -5 $T/err.txt
import json, sys
line = [l for l in open(sys.argv[4]) if '"results"' in l][-1]
x = json.loads(line[line.index("{"):])["results"][-1]
print("ROUND", *sys.argv[1:3], sys.argv[3][:10], *(f"{k}={x[k]}" for k in ("immediate_keyword_read_p95_ms", "immediate_keyword_read_median_ms", "immediate_hybrid_read_p95_ms")), flush=True)
PY
done; done; done

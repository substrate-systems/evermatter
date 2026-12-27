set -u; cd "$W"
sizes="8000"; commits="5925717b0f72640fec764150fd55dc15e4fc6bc6 eadfbd90103d06aa690a5a5975df31bf78b39203 58bbd3e0e13c69a8a8547e5cfbf5416539a760fa"
for c in $commits; do git fetch -q --depth 1 origin $c && git worktree add -q --detach $T/$c $c || { echo "RED no $c"; exit 1; }; done
for round in 1 2 3; do for c in $commits; do
  ( cd $T/$c && TMPDIR=$T PYTHONPATH=src timeout 420 python scripts/semantic_write_latency.py --sizes $sizes --attempts 1 > $T/out.txt 2> $T/err.txt; echo "exit $?" >> $T/err.txt )
  python - "$round" "$c" "$T/out.txt" <<'PY' || tail -5 $T/err.txt
import json, sys
line = [l for l in open(sys.argv[3]) if '"results"' in l][-1]
x = json.loads(line[line.index("{"):])["results"][-1]
print("ROUND", sys.argv[1], sys.argv[2][:10], *(f"{k}={x[k]}" for k in ("immediate_keyword_read_p95_ms", "immediate_keyword_read_median_ms", "immediate_hybrid_read_p95_ms", "commit_median_ms", "validate_median_ms", "cold_preflight_ms", "read_after_write_median_ms", "cold_read_after_write_ms")), flush=True)
PY
done; done

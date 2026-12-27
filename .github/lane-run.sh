set -u; cd "$W"
sizes="8000"; commits="383f6392da31a0133da548001db7b139032b47fa c777295b02a8f289f3ec1bcba20603d173f047a8 fcd01b6a45c2f46469a6ca17fbdf2b2e7b700f18 30c1f3e3b9c38624f208d2b1da0619163d47636d"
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

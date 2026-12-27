set -u; cd "$W"
sizes="8000"
A=383f6392da31a0133da548001db7b139032b47fa
commits="$A $(for c in 620e140f7f 0735ea5c3a c25059d80a c777295b02; do echo @$c; done)"
git fetch -q --depth 40 origin c777295b02a8f289f3ec1bcba20603d173f047a8 || { echo "RED no history"; exit 1; }
real=""; for c in $commits; do s=$(git rev-parse "${c#@}^{commit}") || { echo "RED no $c"; exit 1; }; git worktree add -q --detach $T/$s $s || exit 1; real="$real $s"; done
cat > $T/profiled.py <<'PY'
import cProfile, io, pstats, runpy, sys
sys.path.insert(0, "scripts")
import semantic_write_latency as gate
inner = gate._immediate_reads
seen = []
def first(vault, path, version):
    if seen:
        return inner(vault, path, version)
    seen.append(1)
    profile = cProfile.Profile()
    found = profile.runcall(inner, vault, path, version)
    for order, most in (("cumulative", 70), ("tottime", 25)):
        text = io.StringIO()
        pstats.Stats(profile, stream=text).strip_dirs().sort_stats(order).print_stats(most)
        print("PROFILE", order, text.getvalue(), file=sys.stderr, flush=True)
    print("FIRST", found, file=sys.stderr, flush=True)
    return found
gate._immediate_reads = first
sys.argv = ["semantic_write_latency.py", "--sizes", "8000", "--attempts", "1"]
raise SystemExit(gate.main())
PY
for round in 1 2; do for c in $real; do
  ( cd $T/$c && TMPDIR=$T PYTHONPATH=src timeout 420 python scripts/semantic_write_latency.py --sizes $sizes --attempts 1 > $T/out.txt 2> $T/err.txt; echo "exit $?" >> $T/err.txt )
  python - "$round" "$c" "$T/out.txt" <<'PY' || tail -5 $T/err.txt
import json, sys
line = [l for l in open(sys.argv[3]) if '"results"' in l][-1]
x = json.loads(line[line.index("{"):])["results"][-1]
print("ROUND", sys.argv[1], sys.argv[2][:10], *(f"{k}={x[k]}" for k in ("immediate_keyword_read_p95_ms", "immediate_keyword_read_median_ms", "immediate_hybrid_read_p95_ms")), flush=True)
PY
done; done
for c in $real; do case $c in 383f6392da*|c25059d80a*|c777295b02*) echo "==== PROFILE OF ${c:0:10}"; ( cd $T/$c && TMPDIR=$T PYTHONPATH=src timeout 600 python $T/profiled.py 2>&1 >/dev/null | grep -vE "^\s*$" | cut -c1-150 | tail -110 );; esac; done

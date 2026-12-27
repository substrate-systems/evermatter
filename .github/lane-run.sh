set -u; cd "$W"
export EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:tests; ulimit -Sn 8192 || true
related=$(grep -lE "content_admission|admission_identity|published_admission|decide_many|_page_local_path|caller_admission|captured_page_permits|describing_pages|has_page_beside|exact_text_visible|direct_text_references|compiled_history|revision_history" tests/test_*.py | sort -u)
timeout 2400 python -m pytest -q -rfE --tb=short -n 4 --dist loadfile $related tests/test_release_agreement.py tests/test_release_agreement_store.py > $T/tests.txt 2>&1; echo "== tests $(wc -w <<< "$related") files: exit $?"; grep -E "^(FAILED|ERROR) |passed|failed|^E  " $T/tests.txt | cut -c1-300 | tail -60
git worktree add -q --detach $T/before HEAD^ || exit 1
for round in 1 2 3; do for at in $T/before "$W"; do
  ( cd $at && TMPDIR=$T PYTHONPATH=src timeout 420 python scripts/semantic_write_latency.py --sizes 8000 --attempts 1 > $T/out.txt 2> $T/err.txt )
  python - "$round" "$at" "$T/out.txt" <<'PY' || tail -5 $T/err.txt
import json, sys
line = [l for l in open(sys.argv[3]) if '"results"' in l][-1]
x = json.loads(line[line.index("{"):])["results"][-1]
print("ROUND", sys.argv[1], "before" if sys.argv[2].endswith("before") else "after", *(f"{k}={x[k]}" for k in ("immediate_keyword_read_p95_ms", "immediate_keyword_read_median_ms", "immediate_hybrid_read_p95_ms")), flush=True)
PY
done; done

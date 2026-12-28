export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
export T=/tmp/ct; mkdir -p "$T"
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
mkdir -p "$XDG_STATE_HOME" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME"
cd "$W"
run() { python -m pytest -q -p no:cacheprovider --timeout=600 -n 4 --dist loadfile "$@" 2>&1 | tail -45 | cut -c1-600; }
echo "== new cases with the repair"
run tests/test_vault_store_served.py -k "unknown_commit"
echo "== new cases without the repair (both have to fail)"
cp src/evermatter/relation_review.py "$T/kept.py"
git show HEAD^:src/evermatter/relation_review.py > src/evermatter/relation_review.py
run tests/test_vault_store_served.py -k "unknown_commit"
cp "$T/kept.py" src/evermatter/relation_review.py
echo "== rows whose files are refused"
run tests/test_collection_store_service.py -k "refused_row_whose_held_copy or queued_row_whose_files"
echo "== whole modules"
run tests/test_committed_save_keeps_its_answer.py tests/test_relation_review.py tests/test_replace.py tests/test_vault_store_redeem.py tests/test_ownership_review.py

set -uo pipefail
cd "$W"
export PYTHONPATH=src XDG_STATE_HOME=$T/xdg EXOMEM_STATE_ROOT=$T/es EVERMATTER_STATE_ROOT=$T/ev EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 TRACE=$T/trace
mkdir -p $T/xdg $T/es $T/ev
python - <<'P'
from pathlib import Path
p = Path("src/evermatter/mutation_terminal.py")
t = p.read_text()
a = '    """Whether a commit or an already satisfied write accounts for all the input it received."""\n'
assert a in t
t = t.replace(a, a + '''    import os, traceback
    with open(os.environ["TRACE"] + str(os.getpid()), "a") as f:
        frame = traceback.extract_stack(limit=2)[0]
        leaf_ = result.get("leaf_result", result) if isinstance(result, Mapping) else None
        f.write(f"{os.environ.get('PYTEST_CURRENT_TEST')} | {frame.name}:{frame.lineno} | omits={getattr(custody, 'omits_parts', None)} copies={getattr(custody, 'finds_copies', None)} | committed={committed} files={files} full={full_reply} receipt={receipt} | omitted={omitted_input(result)} reply={has_save_reply(result)} | {sorted(leaf_)[:14] if isinstance(leaf_, Mapping) else type(result).__name__}\\n")
''')
p.write_text(t)
P
python -m pytest -q --tb=short -rfE -n 4 --dist loadfile tests/test_write_intake_carried.py tests/test_write_intake_files.py tests/test_write_intake_guards.py tests/test_write_intake_late_settle.py tests/test_write_intake_redeem.py tests/test_write_intake_supersede.py tests/test_save_answer_receipt.py > $T/out 2>&1
tail -3 $T/out
grep '^FAILED' $T/out | sed 's/ - .*//; s/^FAILED //' > $T/failed
echo "== TRACE"
while read -r n; do grep -hF "$n " $T/trace* | cut -c1-420 | tail -4; done < $T/failed
echo "== OUT"
grep -v 'WARNING\|INFO ' $T/out | cut -c1-260 | tail -1500
echo "== BASE CODE, NEW TESTS"
git checkout -q HEAD^ -- src
python -m pytest -q --tb=no -rfE -n 4 --dist loadfile tests/test_write_intake_carried.py tests/test_write_intake_files.py tests/test_write_intake_guards.py tests/test_write_intake_late_settle.py tests/test_write_intake_redeem.py tests/test_write_intake_supersede.py tests/test_save_answer_receipt.py 2>&1 | grep '^FAILED\|passed' | cut -c1-200

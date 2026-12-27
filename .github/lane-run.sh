set -u; cd "$W"
timed() { local t=$SECONDS name=$1; shift; "$@" > "$T/$name.txt" 2>&1; echo "TIME $name rc=$? $((SECONDS - t)) s"; }
sum() { grep -E '^FAILED|^ERROR|^E  | passed| failed|every test|modules and tests' "$T/$1.txt" | cut -c1-260 | head -${2:-12}; }
cat > $T/job.py <<'PY'
# Runs the `run` steps of a job of ci.yml, as the workflow writes them. Usage: job.py JOB [PART] [full]
import os, subprocess, sys, time
import yaml
job, part, full = sys.argv[1], (sys.argv[2:] + [""])[0], "full" in sys.argv
spec = yaml.safe_load(open(".github/workflows/ci.yml"))["jobs"][job]
env = {**os.environ, "GITHUB_ENV": f"{os.environ['T']}/github_env", "RUNNER_TEMP": os.environ["T"]}
known = {"${{ github.workspace }}": os.getcwd(), "${{ matrix.part }}": part,
         "${{ needs.scope.outputs.full != 'true' && '--pull-request' || '' }}": "" if full else "--pull-request"}
def filled(values):
    out = {}
    for key, value in (values or {}).items():
        for find, put in known.items():
            value = str(value).replace(find, put)
        assert "${{" not in value, value
        out[key] = value
    return out
env.update(filled(spec.get("env")))
open(env["GITHUB_ENV"], "w").close()
failed = 0
for step in spec["steps"]:
    if "run" not in step or (step.get("if") == "matrix.part == 'recalls'" and part != "recalls"):
        continue
    begin = time.time()
    code = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]], env={**env, **filled(step.get("env"))}).returncode
    print(f"STEP {step['name']} rc={code} {time.time() - begin:.0f} s", flush=True)
    env.update(line.split("=", 1) for line in open(env["GITHUB_ENV"]).read().splitlines())
    if code:
        failed = 1
        break
sys.exit(failed)
PY
export T
echo "== guards"
timed guards .venv/bin/python -m pytest -q -n 4 -p no:cacheprovider tests/test_engine_test_tiers.py tests/test_ci_reliability_contract.py tests/test_merge_queue.py tests/test_read_engine_literals.py tests/test_repository_docs_reads.py tests/test_scaffold_no_leak.py tests/test_ci_reruns.py tests/test_public_artifact_privacy.py tests/test_uv_lock_policy.py
sum guards 40
echo "== collected ids"
P=.venv/bin/python
git show HEAD^:.github/workflows/ci.yml > $T/old.yml
old=$(sed -n '/pytest -q native\/test_read_engine.py/,/^      # The conformance/p' $T/old.yml | grep -oE 'native/test_[A-Za-z0-9_*]+\.py' | sort -u)
PYTHONPATH=tests $P -m pytest -q -p conftest --collect-only $(ls $old | sort -u) 2>&1 | grep '::' | sort > $T/before.txt
for part in "pages and searches" recalls doors; do EVERMATTER_READ_ENGINE_DEBUG_BINARY=x $P native/run_tests.py "$part" --collect-only 2>&1 | grep '::' > "$T/ids_$part.txt"; done
cat "$T"/ids_*.txt | sort > $T/after.txt
echo "before $(wc -l < $T/before.txt) after $(wc -l < $T/after.txt) twice $(uniq -d $T/after.txt | wc -l)"
cmp $T/before.txt $T/after.txt && echo "SAME IDS" || diff $T/before.txt $T/after.txt | head -20
echo "== the jobs of a Full run"
timed build $P $T/job.py read-engine-build; grep '^STEP' $T/build.txt; grep -E 'test result|^error' $T/build.txt | head
ls -la native-target/wheels native-target/debug/evermatter-read | tail -3
chmod -x native-target/debug/evermatter-read
for part in doors "pages and searches" recalls; do
  n=full_${part%% *}
  timed $n $P $T/job.py read-engine-tests "$part" full; grep '^STEP' $T/$n.txt; sum $n
done
sum full_recalls 3; tail -5 $T/full_recalls.txt | cut -c1-200

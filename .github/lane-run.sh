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
P=.venv/bin/python
echo "== the jobs of a Full run"
timed build $P $T/job.py read-engine-build; grep '^STEP' $T/build.txt; grep -E 'test result|^error' $T/build.txt | head
[ -x native-target/debug/evermatter-read ] || { tail -30 $T/build.txt; exit 1; }
ls -la native-target/packages native-target/debug/evermatter-read | tail -3
chmod -x native-target/debug/evermatter-read
for part in doors "pages and searches" recalls; do
  n=full_${part%% *}
  timed $n $P $T/job.py read-engine-tests "$part" full; grep '^STEP' $T/$n.txt; sum $n
done
sum full_recalls 3; tail -5 $T/full_recalls.txt | cut -c1-200

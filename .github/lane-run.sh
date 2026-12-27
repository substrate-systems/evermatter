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
echo "== before: $(cd /; rustc --version)  in the repository: $(rustc --version)"
echo "== the jobs of a Full run"
timed build $P $T/job.py read-engine-build; grep '^STEP' $T/build.txt; grep -E 'test result|^error|^warning: .*generated|panicked' $T/build.txt | head -20
[ -x native-target/debug/evermatter-read ] || { grep -nE -A12 '^error' $T/build.txt | head -90; tail -30 $T/build.txt; }
echo "== compilers named in the binary of the wheel"
mkdir -p $T/unzip; (cd $T/unzip; unzip -qo $W/native-target/packages/evermatter_core-*.whl; find . -name evermatter-read -exec sh -c 'strings -a "$1" | grep -aoE "rustc version [0-9.]+[^)]*|/rustc/[0-9a-f]{12}" | sort | uniq -c' _ {} \;)
M=native/read-engine/Cargo.toml
echo "== other compilers"
for v in 1.90.0 1.100.1; do
  rustup toolchain install $v --profile minimal > /dev/null 2>&1
  echo "-- $v, as the manifest asks"; CARGO_TARGET_DIR=$T/other cargo +$v test --locked --manifest-path $M > $T/refuse.txt 2>&1; echo "rc=$?"; grep -E '^error|rustc' $T/refuse.txt | head -4
  echo "-- $v, forced"; CARGO_TARGET_DIR=$T/other cargo +$v test --locked --ignore-rust-version --manifest-path $M fold:: > $T/forced.txt 2>&1; echo "rc=$?"; grep -vE 'Compiling|Downloaded' $T/forced.txt | tail -28 | cut -c1-330
done
if [ -x native-target/debug/evermatter-read ]; then
  chmod -x native-target/debug/evermatter-read
  for part in doors "pages and searches" recalls; do
    n=full_${part%% *}
    timed $n $P $T/job.py read-engine-tests "$part" full; grep '^STEP' $T/$n.txt; sum $n
  done
fi
echo "== the contract file"
timed contract $P -m pytest -q -p no:cacheprovider -n 4 --dist loadfile tests/test_ci_reliability_contract.py tests/test_repository_docs_reads.py; sum contract

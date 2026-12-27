export PYTHONPATH=src:tests:benchmarks EVERMATTER_DISABLE_EMBEDDINGS=1
export T=/tmp/ct; mkdir -p "$T"
export XDG_STATE_HOME="$T/state" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data" TMPDIR="$T"
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
# Each failed test is written down when it fails, so that a step which reaches its time limit still names them.
mkdir -p "$T/plugin"
cat > "$T/plugin/lane_failures.py" <<'PY'
import os


def pytest_runtest_logreport(report):
    if not report.failed or "PYTEST_XDIST_WORKER" in os.environ:
        return
    with open(os.environ["LANE_FAILED"], "a", encoding="utf-8") as names:
        names.write(report.nodeid + "\n")
    with open(os.environ["LANE_FAILED"] + ".text", "a", encoding="utf-8") as text:
        last = "\n".join(report.longreprtext.splitlines()[-45:])
        text.write(f"--- {report.nodeid} [{report.when}]\n{last}\n")
PY
worst=0
step() {  # step NAME SECONDS COMMAND...
    local name=$1 seconds=$2 code; shift 2
    echo "=== $name $(date +%T)"
    timeout -k 20 "$seconds" "$@"; code=$?
    echo "EXIT $name $code"
    [ "$code" = 0 ] || worst=1
}
run() {  # run NAME SECONDS PYTEST-ARGS...
    local name=$1 seconds=$2; shift 2
    export LANE_FAILED="$T/failed-$name"
    step "$name" "$seconds" env PYTHONPATH="$PYTHONPATH:$T/plugin" python -m pytest -p lane_failures -q --tb=short -rs "$@"
    [ -f "$LANE_FAILED" ] || return 0
    sed "s/^/RED $name /" "$LANE_FAILED"
    head -c 60000 "$LANE_FAILED.text"
}
again() {  # again NAME: the failed tests of the step NAME alone, one after another, then the same against the source of HEAD^
    [ -s "$T/failed-$1" ] || return 0
    local kept=$worst
    sort -u "$T/failed-$1" | head -40 > "$T/again-$1"
    mapfile -t names < "$T/again-$1"
    run "$1-alone" 900 --timeout 300 "${names[@]}"
    git checkout -q HEAD^ -- src
    run "$1-on-the-public-source" 900 --timeout 300 "${names[@]}"
    git checkout -q HEAD -- src
    worst=$kept
}
new=tests/test_store_save_proof.py
tests() {
    local name=$1 seconds=$2; shift 2
    run "$name" "$seconds" -n 4 "$@"
}
tests proof 900 "$new"
tests settling 900 tests/test_store_save_settling.py
# The order of two threads decides one of these tests, so it runs twenty times.
for turn in $(seq 20); do
    run "turns$turn" 120 --timeout 100 tests/test_store_save_settling.py -k "two_calls_at_once" > "$T/turns.log" 2>&1
    grep -E "^EXIT|^RED" "$T/turns.log"
    grep -q "EXIT turns$turn 0" "$T/turns.log" || cat "$T/turns.log"
done
tests audit 900 tests/test_save_audit_expiry.py tests/test_save_audit_kept.py tests/test_save_settlement.py tests/test_save_route_opening.py
tests claims 1800 tests/test_write_intake_late_settle.py tests/test_write_intake_sweep.py tests/test_write_intake_redeem.py \
    tests/test_write_intake_supersede.py
tests place 600 tests/test_save_place.py
kept=$worst

echo "=== without the look at the landing of the row's own call"
python - <<'PY'
import pathlib
for name, condition, other in (
    ("write_intake_redeem.py", "        landed = _landed_meanwhile(taken)\n", "        landed = False\n"),
    ("write_intake_kept.py", "    landed = stands == \"applied\" and row[\"own_call\"]\n", "    landed = False\n"),
):
    file = pathlib.Path("src/evermatter") / name
    text = file.read_text("utf-8")
    assert text.count(condition) == 1, name
    file.write_text(text.replace(condition, other), "utf-8")
PY
tests unlooked 900 tests/test_write_intake_late_settle.py tests/test_write_intake_sweep.py \
    -k "is_not_written_again or made_once_by_its_redeem_and_its_resend"
git checkout -q HEAD -- src
git status --short | head
worst=$kept

for name in proof settling audit claims place; do again $name; done
tests guards 900 $(grep '^tests/' tests/pr_guard_modules.txt)
version=$(sed -n 's/^ *RUFF_VERSION: *"\{0,1\}\([0-9.]*\)"\{0,1\}.*/\1/p' .github/workflows/ci.yml | head -1)
step ruff 120 uvx --from "ruff${version:+==$version}" ruff check $(git diff --name-only HEAD^ HEAD -- '*.py')
step gate 600 python scripts/validate-public-artifacts.py --repository
tests intake 2400 $(ls tests/test_write_intake*.py tests/test_save_route*.py tests/test_capture_contention*.py tests/test_cloud_kept_save.py \
    | grep -v -e late_settle -e intake_sweep -e intake_redeem -e supersede -e route_opening)
again intake
exit "$worst"

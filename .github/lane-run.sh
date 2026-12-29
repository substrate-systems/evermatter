set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() {
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^=.*(passed|failed|error).*=$" "$1" | cut -c1-260
  grep -E "^(E  |_____)" "$1" | cut -c1-1400 | head -150
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  PYTHONPATH="$W/src:$W/tests:$W/benchmarks" timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}
bench() {  # NAME TREE [SETTING=VALUE ...]
  local name=$1 tree=$2; shift 2
  [ $SECONDS -lt 5700 ] || { echo "$name: NOT RUN, no time"; bad="$bad $name"; return; }
  ( cd "$tree" && env PYTHONPATH="$tree/src:$tree/tests:$tree/native:$tree/benchmarks" SECONDS_OF_READS=180 PAGES=30 ROWS=40 FOLDERS=600 \
      BURNERS=2.5 CALLERS=4 "$@" timeout 1500 "$PY" -m pytest -q -s --tb=short -p conftest native/test_read_door_time.py ) > "$T/$name.txt" 2>&1
  said "$name" $?
  grep -E "^== (ready|measured)" "$T/$name.txt" | cut -c1-60000
  shown "$T/$name.txt"
}
nproc
stage "the unit tests"
tests unit 1800 -n auto tests/test_read_door_*.py tests/test_read_engine_*.py tests/test_service_ingress.py tests/test_call_ledger.py \
  tests/test_auth_*.py tests/test_session_*.py tests/test_server_auth.py tests/test_shared_oauth_storage.py tests/test_local_ingress*.py \
  tests/test_connector_principal.py tests/test_connector_boundary.py tests/test_remote_owner_http.py tests/test_fastmcp4_protocol.py \
  tests/test_tool_failure_logging.py tests/test_collection_title_while_creating.py tests/test_ci_reliability_contract.py

stage "the engine"
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] || { echo "STOP: no engine"; exit 3; }
cargo build --locked --manifest-path $M 2>&1 | tail -1
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$W/native/read-engine/target/debug/evermatter-read"

stage "the door's service tests"
PYTHONPATH="$W/src" timeout 2400 "$PY" native/run_tests.py doors > "$T/doors.txt" 2>&1; said doors $?
shown "$T/doors.txt"
stage "the record queries' parity"
PYTHONPATH="$W/src:$W/tests:$W/native" timeout 900 "$PY" -m pytest -q -rfE --tb=short -p conftest -n auto native/test_query_records_parity.py \
  --deselect=native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole > "$T/parity.txt" 2>&1; said parity $?
shown "$T/parity.txt"

stage "the specification"
( source infra/tool-versions.env; timeout 600 node scripts/openspec_strict_gate.mjs -- npm exec --yes "@fission-ai/openspec@$OPENSPEC_VERSION" -- ) > "$T/spec.txt" 2>&1; said specification $?
tail -5 "$T/spec.txt" | cut -c1-600

git worktree add -q "$T/before" HEAD^
cp native/test_read_door_time.py "$T/before/native/"
cat > "$T/count_cost.py" <<'EOF'
"""What the door's status costs a processor in a second in which one comparison ended, beside many kept ones."""
import time
from contextlib import closing

from evermatter.read_door_process import Door
from evermatter.read_door_shadow import Compared, Read, Shadow

PARTS = {part: 1.5 for part in "arrive sign_in trace call admit place window frame engine release filter receipt".split()}


def test_cost(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_READ_DOOR_READ_MEMORY", "on")

    def read(command, n):
        return Read(command, compared=Compared("same"), input=str(n % 500), worker_ms=100.0 + n % 90, door_ms=50.0 + n % 7, timings=PARTS)

    with closing(Shadow(vault)) as store:
        for command in ("read_memory", "record_memory", "ask_memory", "activate_context"):
            store.keep([read(command, n) for n in range(4000)], [])
        door = Door()
        door.shadow = store
        spent = []
        for n in range(20):
            store.keep([read("read_memory", n)], [])
            began, used = time.perf_counter(), time.thread_time()
            door.status()
            spent.append(((time.perf_counter() - began) * 1000, (time.thread_time() - used) * 1000))
            time.sleep(1)
    print("== status", "mean cpu ms per second", round(sum(cpu for _, cpu in spent) / len(spent), 1),
          "longest ms", round(max(wall for wall, _ in spent), 1))
EOF
for tree in "$T/before" "$W"; do
  cp "$T/count_cost.py" "$tree/tests/test_zz_count_cost.py"
  ( cd "$tree" && PYTHONPATH="$tree/src:$tree/tests" timeout 300 "$PY" -m pytest -q -s --tb=short tests/test_zz_count_cost.py ) > "$T/cost.txt" 2>&1; said "status cost" $?
  grep "^== status\|== status" "$T/cost.txt"; shown "$T/cost.txt"
  rm "$tree/tests/test_zz_count_cost.py"
done

for round in 1 2; do
  stage "only the page reads on, before, $round"
  bench "live-before$round" "$T/before" SHADOWED=1
  stage "only the page reads on, after, $round"
  bench "live-after$round" "$W" SHADOWED=1
  stage "every command on, before, $round"
  bench "all-before$round" "$T/before"
  stage "every command on, after, $round"
  bench "all-after$round" "$W"
done

stage "where a served read spends its time"
cat > "$T/stacks.py" <<'EOF'
"""The functions below ``_serve`` by their share of its samples."""
import collections
import sys

whole, below = 0, collections.Counter()
for line in open(sys.argv[1], encoding="utf-8"):
    stack, _, count = line.rpartition(" ")
    frames = [frame.replace("evermatter/", "") for frame in stack.split(";")]
    at = next((n for n, frame in enumerate(frames) if frame.startswith("_serve ") and "read_door_serve" in frame), None)
    if at is None:
        continue
    whole += int(count)
    for frame in dict.fromkeys(frames[at + 1:]):
        below[frame] += int(count)
print("== stacks", sys.argv[2], "samples", whole)
for frame, count in below.most_common(70):
    print(f"   {100 * count / max(whole, 1):5.1f}% {frame[-110:]}")
EOF
sudo sysctl -w kernel.yama.ptrace_scope=0
( for _ in $(seq 150); do grep -q "^== ready activate_context" "$T/profile.txt" 2>/dev/null && break; sleep 2; done; sleep 10
  door=$(pgrep -f "evermatter.read_door_process" | head -1)
  for kind in idle gil; do
    timeout 100 uvx py-spy record --pid "$door" --rate 100 --duration 70 --nonblocking --function --format raw --$kind \
      -o "$T/$kind.raw" > "$T/spy-$kind.txt" 2>&1 || tail -3 "$T/spy-$kind.txt"
  done ) &
spy=$!
bench profile "$W" PYTHONUNBUFFERED=1 SHADOWED=1
wait $spy
for kind in idle gil; do "$PY" "$T/stacks.py" "$T/$kind.raw" "$kind"; done

stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]

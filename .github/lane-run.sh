set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
M=native/read-engine/Cargo.toml
RELEASE="$W/native/read-engine/target/release/evermatter-read" DEBUG="$W/native/read-engine/target/debug/evermatter-read"
export PYTHONPATH="$W/src:$W/tests:$W/native"
bad=""
stage() { echo "== $(date +%H:%M:%S) $*"; }
said() { echo "$1: exit $2"; [ "$2" = 0 ] || bad="$bad $1"; }
shown() {  # FILE: the counts, each red test by name, and what it said
  grep -E "^[0-9]+ (passed|failed)|^(FAILED|ERROR) |^drawn recalls:|^=.*(passed|failed|error).*=$" "$1" | cut -c1-400
  grep -E "^(E  |_____)" "$1" | cut -c1-900 | head -90
}
tests() {  # NAME SECONDS ARGS
  local name=$1 limit=$2; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > "$T/$name.txt" 2>&1; said "$name" $?
  shown "$T/$name.txt"
}

stage "the engine"
cargo build --release --locked --manifest-path $M 2>&1 | tail -1
cargo build --locked --manifest-path $M 2>&1 | tail -1
[ -x "$RELEASE" ] && [ -x "$DEBUG" ] || { echo "STOP: no engine"; exit 3; }
export EVERMATTER_READ_ENGINE_BINARY="$RELEASE" EVERMATTER_READ_ENGINE_DEBUG_BINARY="$DEBUG"

stage "the drawn arguments, the purpose and the nulls"
tests drawn 900 -s -p conftest native/test_recall_parity.py::test_a_drawn_recall_is_pythons_reply_or_is_handed_back_by_name native/test_recall_parity.py::test_a_recall_with_a_purpose_is_left_to_python native/test_recall_parity.py::test_a_null_that_python_refuses_is_not_answered_by_the_engine

stage "the door's and the client's own tests"
tests door 900 -n 4 --dist worksteal tests/test_read_door_*.py tests/test_read_engine_*.py
tests client 600 -p conftest native/test_read_engine.py

stage "the planted mistake: the encoding error is not caught"
CLIENT=src/evermatter/read_engine_client.py
cp $CLIENT "$T/kept"
sed -i 's/except UnicodeEncodeError as error:/except ZeroDivisionError as error:/' $CLIENT
if cmp -s $CLIENT "$T/kept"; then echo "planted surrogate: the edit changed nothing"; bad="$bad planted"; else
  timeout 300 "$PY" -m pytest -q -rfE --tb=short tests/test_read_door_faults.py -k utf8 > "$T/planted.txt" 2>&1; code=$?
  cp "$T/kept" $CLIENT
  echo "planted surrogate: exit $code (1 means that the tests caught it)"
  grep -E "^[0-9]+ (passed|failed)|^FAILED |^=.*(passed|failed|error).*=$" "$T/planted.txt" | cut -c1-200 | head -6
  [ "$code" = 1 ] || bad="$bad planted"
fi

stage "end after $SECONDS s; steps that failed:${bad:- none}"
[ -z "$bad" ]

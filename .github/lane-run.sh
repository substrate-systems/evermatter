set -u
cd "$W" || exit 1
b=0
python -m pytest -q -rfE --tb=short -n 4 -o timeout=600 -p no:cacheprovider tests/test_error_circle.py $(ls tests/test_log*.py tests/test_collection_store*.py tests/test_committed_save*.py tests/test_server*.py tests/test_vault_store_served.py tests/test_write_intake_settle.py tests/test_dotenv*.py) > /tmp/t.txt 2>&1 || b=1
grep -E "^(FAILED|ERROR)|passed|failed" /tmp/t.txt | cut -c1-400; [ $b = 0 ] || tail -150 /tmp/t.txt | cut -c1-300
uvx ruff@0.14.0 check src/evermatter/logging_config.py src/evermatter/collection_store tests/test_error_circle.py
echo "== the old source"; git show HEAD~1:src/evermatter/logging_config.py > /tmp/old1; cp src/evermatter/logging_config.py /tmp/new1; cp src/evermatter/collection_store/connection.py /tmp/new2
cp /tmp/old1 src/evermatter/logging_config.py; git show HEAD~1:src/evermatter/collection_store/connection.py > src/evermatter/collection_store/connection.py
( ulimit -v 12000000; python -m pytest -q -rfE --tb=line -p no:cacheprovider tests/test_error_circle.py 2>&1 | grep -E "^(FAILED|ERROR)|passed|failed" | cut -c1-300 )
cp /tmp/new1 src/evermatter/logging_config.py; cp /tmp/new2 src/evermatter/collection_store/connection.py; git status --short | head -5
B="$RUNNER_TEMP/rel"; mkdir -p "$B"; cd "$B"
one() { local T; T=$(mktemp -d "$B/run.XXXX"); mkdir -p "$T"/{home,cfg,state,cache,ev,lease,work,vault,coord}
  local E=(env -i PATH="$V/bin:/usr/bin:/bin" LANG=C.UTF-8 HOME="$T/home" XDG_CONFIG_HOME="$T/cfg" XDG_STATE_HOME="$T/state" XDG_CACHE_HOME="$T/cache" EVERMATTER_STATE_DIR="$T/ev" EVERMATTER_WRITER_LEASE_STATE_DIR="$T/lease" EVERMATTER_VAULT_PATH="$T/vault" EVERMATTER_DISABLE_EMBEDDINGS=1 T="$T" PYSPY="$PYSPY")
  cd "$T/work"; echo "=== $1"
  "${E[@]}" evermatter init --vault "$T/vault" > "$T/init.log" 2>&1 || tail -5 "$T/init.log"
  "$PY" -I "$W/.github/pages.py" "$T/vault" 300
  if [ "$1" = store ]; then
    local w o; w=$(openssl rand -hex 16); o=$(openssl rand -hex 16)
    "${E[@]}" EVERMATTER_LEASE_COORDINATOR_DB="$T/coord/lease.db" EVERMATTER_LEASE_COORDINATOR_TOKEN="$w" EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN="$o" "$PY" -m evermatter.lease_coordinator --host 127.0.0.1 --port 8770 > "$T/coord.log" 2>&1 &
    CO=$!; for n in $(seq 1 60); do (echo > /dev/tcp/127.0.0.1/8770) 2>/dev/null && break; sleep 1; done
    E+=(EVERMATTER_WRITER_LEASE_URL=http://127.0.0.1:8770 EVERMATTER_WRITER_LEASE_TOPOLOGY=single-host EVERMATTER_WRITER_LEASE_VAULT_ID=main EVERMATTER_WRITER_LEASE_REPLICA_ID=local EVERMATTER_WRITER_LEASE_TOKEN="$w" EVERMATTER_WRITER_LEASE_PREFERRED=1)
    "$PY" - "$W/benchmarks/membench/outcome/incidents/store.py" > "$T/work/loans.md" <<'P'
import re, sys
print(re.search(r'ENROLMENT_MANIFEST = """(.*?)"""', open(sys.argv[1]).read(), re.S)[1], end="")
P
    "${E[@]}" EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN="$o" evermatter collections create --vault "$T/vault" --manifest-path "Records/Library loans/_collection.md" --manifest-file "$T/work/loans.md" --why "enrol the test store" 2>&1 | tail -2 | cut -c1-500
    "${E[@]}" EVERMATTER_LEASE_COORDINATOR_OPERATOR_TOKEN="$o" evermatter store-mode migrate --vault "$T/vault" --apply --why "throwaway test vault" > "$T/mig.log" 2>&1; local rc=$?
    echo "migrate exit $rc"; tail -2 "$T/mig.log" | cut -c1-600
    grep -rl "vault-store-v1" "$T/ev" "$T/state" 2>/dev/null | head -2 | sed "s#$T##"
    [ $rc = 0 ] || { kill $CO; tail -3 "$T/coord.log"; cd "$B"; return; }
  fi
  "${E[@]}" timeout -k 20 1500 "$PY" -I "$W/.github/cases.py" 2>&1; echo "exit $?"; tail -3 "$T/server.log" | cut -c1-300; [ "$1" = files ] || kill $CO; cd "$B"; }
timeout 200 uv venv -q "$B/spy" && timeout 200 uv pip install -q --python "$B/spy/bin/python" py-spy; export PYSPY="$B/spy/bin/py-spy"; ls -la "$PYSPY" || exit 4
for v in 0.265.0; do
  V="$B/venv-$v"; PY="$V/bin/python"; timeout 200 uv venv -q --python 3.13 "$V"; echo venv; timeout 600 uv pip install -q --python "$PY" "evermatter[embeddings]==$v" || exit 3
  timeout 600 uv pip install -q --python "$PY" --no-deps --reinstall "$W" || exit 5
  "$PY" -c 'import importlib.metadata as m; print("installed", m.version("evermatter"))'
  one store; sleep 3
done

exit $b

export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
unshare -Urm true && echo 'user namespaces: yes' || echo 'user namespaces: NO'
. infra/tool-versions.env; ruff() { uvx --from "ruff==$RUFF_VERSION" ruff "$@"; }
# Clippy judges the files that this change touches; the ones before it have their own findings.
own() { printf '%s\n' src/backlinks.rs src/json.rs src/main.rs src/protocol.rs src/read.rs src/recall/mod.rs src/records.rs src/records/statement.rs src/sandbox.rs src/search/browse.rs src/search/filters.rs src/search/mod.rs src/search/query.rs src/shown.rs  > $T/own.txt; test -s $T/own.txt && grep -aF -f $T/own.txt $1; }
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { grep -aE -A12 "^(error|warning)" $T/build.txt | head -90; tail -5 $T/build.txt; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
cat > $T/probe.py <<'P'
import json, os, subprocess, time
from evermatter.query_engine import sql_policy
N = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n WHERE x < {}) "
names = sorted(name for names in sql_policy.available_functions().values() for name in names)
print("count is allowed:", "count" in names)
for sql in (N.format(5) + "SELECT x FROM n", N.format(5) + "SELECT count(*) FROM n", N.format(5) + "SELECT count(x) FROM n",
            N.format("x + 1") + "SELECT x FROM n LIMIT 3", N.format("x + 1") + "SELECT x FROM n",
            N.format("x + 1") + "SELECT count(x) FROM n", N.format("x + 1") + "SELECT count(*) FROM n", "SELECT count(*) FROM (SELECT 1 AS a)"):
    start = {"sql": sql, "functions": names, "table_functions": sorted(sql_policy.TABLE_FUNCTIONS),
             "discovery_limits": sql_policy.DISCOVERY_LIMITS, "run_limits": sql_policy.SANDBOX_LIMITS, "cpu_seconds": 1}
    run = {"Run": {"types": [], "beside": 0, "most_bytes": 100000, "most_rows": 100000}}
    began = time.monotonic()
    done = subprocess.run([os.environ["EVERMATTER_READ_ENGINE_BINARY"], "run-statement"], env={}, capture_output=True, text=True,
                          input=json.dumps(start) + "\n" + json.dumps(run) + "\n")
    print(sql[80:], "->", done.returncode, f"{time.monotonic() - began:.3f} s", done.stdout[-300:].replace("\n", " | "), done.stderr[:300])
P
PYTHONPATH=src python $T/probe.py
sed -i 's/if allowed { Authorization::Allow } else/if !allowed { eprintln!("denied {:?} {:?}", context.action, context.database_name); }\n        if allowed { Authorization::Allow } else/' native/read-engine/src/sandbox.rs
cargo build --locked --manifest-path $M 2>&1 | grep -aE -A8 "^error" | head -30; PYTHONPATH=src python $T/probe.py
native ends native/test_query_records_parity.py -k "ends_with_its_read"
echo "PROBE DONE"

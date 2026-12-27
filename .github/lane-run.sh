export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" T=$(mktemp -d) RED= M=native/read-engine/Cargo.toml; mkdir -p /tmp/ct
export EVERMATTER_READ_ENGINE_BINARY=$CARGO_TARGET_DIR/debug/evermatter-read EVERMATTER_DISABLE_EMBEDDINGS=1
[ ! -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ] || sudo -n sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
cargo build --locked --manifest-path $M > $T/build.txt 2>&1 && test -x $EVERMATTER_READ_ENGINE_BINARY || { tail -20 $T/build.txt; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
group() { local name=$1; shift; TMPDIR=/tmp/ct PYTHONPATH=src:tests:benchmarks:native python -m pytest -q --timeout=900 --tb=short -rfs -n 4 "$@" > $T/$name.txt 2>&1; local code=$?
  echo "$name exit $code, at $SECONDS s"; grep -qaE " passed| failed" $T/$name.txt || tail -8 $T/$name.txt | cut -c1-300
  grep -aE "^FAILED|^ERROR|^SKIPPED|^E  | passed| failed" $T/$name.txt | cut -c1-400 | sort -u | head -60; [ $code = 0 ] || RED="$RED $name"; }
# What every pull request runs, whatever it changes.
group guards $(grep -v '^#' tests/pr_guard_modules.txt)
# The Python tests of the modules that this change touches.
group statements tests/test_query_engine_governed_sql.py tests/test_record_queries_by_view.py tests/test_saved_sql_views.py tests/test_sql_copy_replica_restore.py tests/test_relational_collections.py tests/test_collection_row_references_composite_end_to_end.py tests/test_collection_store_export.py
group doors tests/test_read_door_end.py tests/test_read_door_on.py tests/test_read_door_recall.py tests/test_read_door_search.py tests/test_read_door_serve.py tests/test_read_door_shadow.py tests/test_read_engine_gate.py tests/test_read_engine_install.py tests/test_records_reads_last_commit.py tests/test_collection_title_while_creating.py tests/test_access.py
. infra/tool-versions.env
node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@${OPENSPEC_VERSION} -- > $T/openspec.txt 2>&1 || RED="$RED openspec"; tail -5 $T/openspec.txt | cut -c1-300
python scripts/check_openspec_archive_discipline.py > $T/archive.txt 2>&1 || RED="$RED archive"; tail -3 $T/archive.txt | cut -c1-300
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: guards, statements, doors, specifications"

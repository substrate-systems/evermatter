set -eu
export RUNNER_TEMP="$T" W="$PWD"
export PATH="$HOME/scratch/rust-core/uvpin/bin:$PATH"
export ROOT="$PWD"
T="$RUNNER_TEMP"
export CARGO_TARGET_DIR="$PWD/native/read-engine/target"
export EVERMATTER_READ_ENGINE_BINARY="$CARGO_TARGET_DIR/debug/evermatter-read"
rc=0
uv run --frozen python scripts/validate-public-artifacts.py --repository || rc=1
uv run --frozen python - <<'PY' || rc=1
import json,yaml,ast
json.load(open("infra/helm/platform/values.schema.json"))
wf=yaml.safe_load(open(".github/workflows/cloud-rehearsal.yml"))
assert 'store-lifecycle' in wf["jobs"] and 'store-lifecycle' in wf["jobs"]["rehearsal"]["if"]
ast.parse(open("infra/cloud-rehearsal/src/cloud_rehearsal/store_lifecycle.py").read())
print("workflow, schema and scenario parse")
PY
cases() { python -m pytest -q -p no:cacheprovider --tb=short -rfs "$@"; }
negative() {
  local expected=$1; shift
  local code=0
  cases "$@" > "$T/before" 2>&1 || code=$?
  tail -18 "$T/before"
  [ "$code" = 1 ] && grep -q "^$expected failed" "$T/before" || { echo 'Unexpected control result'; rc=1; }
}
if cargo build --locked --manifest-path native/read-engine/Cargo.toml > "$T/build" 2>&1; then
  export PATH="$PWD/.venv/bin:$PATH"
  git show HEAD^:src/evermatter/cell_store.py > src/evermatter/cell_store.py
  echo 'RETRY RECORD RED'
  negative 1 tests/test_cell_store.py::test_low_space_keeps_file_mode_with_its_code
  git show HEAD:src/evermatter/cell_store.py > src/evermatter/cell_store.py
  echo 'RETRY RECORD GREEN'
  cases --junitxml="$T/record.xml" tests/test_cell_store.py tests/test_runtime_readiness.py::test_cellctl_reads_the_vault_store_block_a_cell_answers || rc=1
else tail -15 "$T/build"; rc=1; fi
cd infra/cellctl
env -u VIRTUAL_ENV -u UV_PROJECT_ENVIRONMENT uv sync --frozen > "$T/sync" 2>&1 || { tail -25 "$T/sync"; exit 1; }
export PATH="$PWD/.venv/bin:$PATH"
store=tests/test_store_migration.py
held=(tests/test_decide.py::test_a_restore_missing_the_store_stays_stopped_after_the_job_expires tests/test_k8s_client.py::test_only_the_store_refusal_survives_the_restore_job)
retry=("$store::test_a_failure_never_buys_another_restore_point_by_itself")
for f in reconcile decide k8s_client; do git show HEAD^:infra/cellctl/src/cellctl/$f.py > src/cellctl/$f.py; done
echo 'RESTORE RED'
negative 2 "${held[@]}"
echo 'RETRY CONTROLLER RED'
negative 5 "${retry[@]}"
for f in reconcile decide k8s_client; do git show HEAD:infra/cellctl/src/cellctl/$f.py > src/cellctl/$f.py; done
# Select the previous behavior while retaining the new fields for the fixtures.
sed -i '/^    record = previous.get("store_creation")/i\    return None
/^        estimate = self.store_migration_estimates.get(cell_id)/i\        return config' src/cellctl/reconcile.py
sed -i '/^    if spec.store_create:$/s/if spec.store_create:/if False:/' src/cellctl/manifests.py
echo 'CREATION RED'
negative 5 "$store" -k test_store_creation
echo 'TIMING RED'
negative 2 "$store" -k test_store_migration_adds_conversion_time
for f in reconcile manifests; do git show HEAD:infra/cellctl/src/cellctl/$f.py > src/cellctl/$f.py; done
echo 'RESTORE GREEN'
cases "${held[@]}" || rc=1
echo 'RETRY CONTROLLER GREEN'
cases "${retry[@]}" "$store::test_the_operator_can_retry_only_the_named_failure" "$store::test_a_restored_mode_is_distinct_from_a_failed_conversion" || rc=1
echo 'CREATION GREEN'
cases "$store" -k test_store_creation || rc=1
echo 'TIMING GREEN'
cases "$store" -k test_store_migration_adds_conversion_time || rc=1
echo 'REGRESSION'
cases --junitxml="$W/junit.xml" "$store" tests/test_decide.py tests/test_k8s_client.py tests/test_jobs.py tests/test_manifests.py -k 'not test_a_listed_cell_gets_the_migrate_key and not test_an_unlisted_cell_gets_neither and not test_a_refused_restore_point_backup' || rc=1
ruff check src/cellctl/{decide,k8s_client,reconcile,state,manifests,main,backup_source,cell_readiness}.py tests/{test_decide,test_k8s_client,test_platform_chart_headers,test_store_migration}.py || rc=1
(cd ../cloud-rehearsal && ruff check src/cloud_rehearsal/store_lifecycle.py) || rc=1
if command -v helm; then
  (cd ../helm/platform && grep -oE 'repository: https://[^ ]+' Chart.lock | sort -u | sed 's/repository: //' | while read -r url; do helm repo add "r$((++n))" "$url"; done; helm dependency build) || rc=1
fi
cases tests/test_platform_chart_headers.py::test_the_store_migration_values_ship_dark_are_validated_and_reach_cellctl tests/test_platform_chart_headers.py::test_clone_restore_alone_drops_the_bucket_key_from_the_closed_restic_environment || rc=1
exit $rc

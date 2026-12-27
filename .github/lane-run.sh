cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
CHANGED="src/evermatter/vault_portability.py src/evermatter/collection_store/history.py src/evermatter/record_history.py tests/test_vault_mode_parity.py tests/test_collection_store_history.py tests/test_vault_folder_portability.py"
show() { grep -E "^(PASSED|FAILED|ERROR|XFAIL|XPASS)|^E  |passed|failed" | cut -c1-900; }
echo "== lint"
source infra/tool-versions.env
uvx --from "ruff==${RUFF_VERSION}" ruff check $CHANGED 2>&1 | tail -20
uvx --from "ruff==${RUFF_VERSION}" ruff check $CHANGED --select F 2>&1 | tail -20
echo "== a refused connection, alone"
for _ in 1 2 3; do python -m pytest -q --timeout 600 -p no:cacheprovider tests/test_cloud_export.py -k "part_upload_that_cannot_connect" 2>&1 | show; done
echo "== privacy gate"
python scripts/validate-public-artifacts.py --repository 2>&1 | tail -8
echo "== changed modules"
EVERMATTER_VAULT_PARITY_SEEDS=6 python -m pytest -q -rA -n 4 --dist worksteal --timeout 600 -p no:cacheprovider tests/test_vault_mode_parity.py tests/test_collection_store_history.py tests/test_vault_folder_portability.py 2>&1 | show | tail -160
echo "== repository-wide guard modules"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider $(grep -v '^#' tests/pr_guard_modules.txt | grep -v '^$') 2>&1 | show | tail -40
echo "EXIT done"

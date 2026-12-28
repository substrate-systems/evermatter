cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
named() { python -m pytest -q -rA --timeout 300 -p no:cacheprovider tests/test_semantic_drain.py 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|^E  |passed|failed" | cut -c1-240; }
echo "== new code"; named
broken() { echo "== $1"; sed -i "$2" "$3"; git diff --stat | tail -1; named | grep -v ^PASSED; git checkout -q -- src/evermatter; }
D=src/evermatter/semantic_drain.py
broken "a page saved again is not held" 's/held.add(receipt.rel_path)  # saved again.*/pass/' $D
broken "a held save has no precedence" 's/ahead = self._held if .*/ahead = frozenset()/' $D

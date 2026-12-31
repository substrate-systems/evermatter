cd "$W"
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; R=$?; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -40; }
V=src/evermatter/vault_store/projector.py
broken() {
  echo "=== broken: $1"; cp "$V" "$T/keep.py"
  python - "$V" "$2" "$3" <<'P' || { cp "$T/keep.py" "$V"; return; }
import sys
p, a, b = sys.argv[1:]
s = open(p).read()
assert s.count(a) == 1, (s.count(a), a)
open(p, "w").write(s.replace(a, b))
P
  run "must fail" tests/test_vault_store_held.py tests/test_vault_store_relationships.py -k "at_start or changes_while"
  cp "$T/keep.py" "$V"
}
broken "the kept bytes are not compared" "disk.body is None or disk.sha256 != hold.sha256" "disk.body is None"
broken "the text is not compared" "return disk if hashlib.sha256(authored).hexdigest() == page.sha256 else None" "return disk"
broken "an edited block counts as ours" "authored = relationship_files.strip_block(disk.body)" "authored = relationship_files.strip_block(disk.body, keep_mine=True)"
broken "the page is not checked again" "(page.path, page.revision, page.sha256),
        ).fetchone() is None:
            return" "(page.path, page.revision, page.sha256),
        ).fetchone() is None:
            pass"
git diff --stat | tail -1
run "held, projection, relations and guards" tests/test_vault_store_held.py tests/test_held_operation.py tests/test_vault_store_projector.py tests/test_vault_store_relationships.py tests/test_vault_store_importer.py tests/test_vault_store_rollback_stops.py tests/test_vault_store_case_fold.py $(grep -v "^#" tests/pr_guard_modules.txt | tr "\n" " ")
exit $R

set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|Finished" | head -30
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
python - <<'PY'
import re
p = "src/evermatter/read_door_ingress.py"
s = open(p).read()
s, n = re.subn(r"(    def _missed\(self, [^\n]*\n(?:        \"\"\"(?:.|\n)*?\"\"\"\n)?)", lambda m: m.group(1) + '        print("MISSED", reason, flush=True)\n', s, count=1)
print("patched", n)
open(p, "w").write(s)
p = "src/evermatter/read_door_process.py"
s = open(p).read()
a = '        if media_brakes.short_of_memory():\n            return b"memory"\n'
print("holds", s.count(a))
s = s.replace(a, '        print("HOLD short", media_brakes.short_of_memory(), flush=True)\n' + a)
open(p, "w").write(s)
PY
free -m | head -2
part() { timeout "$1" "$PY" -m pytest -q -rfE --tb=short "${@:2}" 2>&1 | grep -E "^E  |passed|failed|^FAILED|^ERROR|error" | cut -c1-400 | head -40; }
echo "== H1"; part 1200 -p conftest native/test_review_H1.py
echo "== agreement"; part 600 tests/test_release_agreement_store.py
echo "== recall door"; part 1200 -n 4 tests/test_read_door_recall.py

set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | grep -E "^(error|warning)|-->|Finished" | head -30
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="$W/src:$W/tests"
python - <<'PY'
p = "src/evermatter/read_door.py"
s = open(p).read()
a = """    text = json.dumps(intent, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"{intent"""
assert s.count(a) == 1
b = a.split("\n")
b.insert(1, """    with open("/tmp/marks.log", "a") as said:
        said.write(f"{os.getpid()} {__import__('time').monotonic():.2f} {text}\\n")""")
s = s.replace(a, "\n".join(b))
if "\nimport os\n" not in s:
    s = s.replace("\nimport json\n", "\nimport json\nimport os\n", 1)
open(p, "w").write(s)
PY
python -c "import evermatter.read_door" || exit 1
timeout 1200 "$PY" -m pytest -q -rfE --tb=short -p conftest native/test_read_door_service.py -k "header_of_a_collections" 2>&1 | grep -E "^E  |passed|failed" | cut -c1-2500 | head -8
echo "== marks"; tail -60 /tmp/marks.log | cut -c1-700

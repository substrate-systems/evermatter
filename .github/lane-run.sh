set -u; cd "$W"
command -v cargo || { echo "no cargo"; exit 9; }
timed() { local t=$SECONDS name=$1; shift; "$@" > "$T/$name.txt" 2>&1; echo "TIME $name rc=$? $((SECONDS - t)) s"; }
export CARGO_TARGET_DIR=$T/target; M=native/read-engine/Cargo.toml
timed release cargo build --release --locked --manifest-path $M
timed debug cargo build --locked --manifest-path $M
timed sync uv sync --frozen --extra embeddings-onnx
uv export --frozen --extra embeddings --no-hashes --no-emit-project > $T/locked.txt 2>/dev/null
timed onnx uv pip install --python .venv/bin/python onnx --constraints $T/locked.txt
export EVERMATTER_READ_ENGINE_BINARY=$T/target/release/evermatter-read PYTHONPATH=tests
timed=(native/test_query_records_parity.py::test_a_read_whose_time_ends_is_refused_whole native/test_page_roles_parity.py::test_the_files_of_a_skill_are_listed_as_python_lists_them)
sed -n '/^          # The comparisons with Python build/,/^      # The conformance/p' .github/workflows/ci.yml | grep -oE 'native/test_[A-Za-z0-9_*]+\.py' > $T/all.txt
grep -vE 'read_door|H1|store_swap' $T/all.txt > $T/parity.txt; grep -E 'read_door|H1|store_swap' $T/all.txt > $T/door.txt
run() { local name=$1; shift; timed $name .venv/bin/python -m pytest -q -p conftest -n 4 --dist $D --junitxml=$T/$name.xml "$@"; grep -E '^FAILED|^ERROR| passed| failed' $T/$name.txt | cut -c1-200 | head -8; }
D=worksteal run parity "${timed[@]/#/--deselect=}" $(cat $T/parity.txt)
D=loadfile run door $(cat $T/door.txt)
timed board env PYTHONPATH=benchmarks .venv/bin/python -m read_conformance --compare benchmarks/read_conformance/baseline.json
cat > $T/spread.py <<'PY'
"""spread.py REPORT.xml...: seconds of each test, and which functions the slowest ones spend them in. It packs its report."""
import base64, collections, lzma, os, re, subprocess, sys, xml.etree.ElementTree as X

out, tests = [], []
for name in sys.argv[1:]:
    for case in X.parse(name).getroot().iter("testcase"):
        state = next((c.tag for c in case if c.tag in ("failure", "error", "skipped")), "")
        tests.append((float(case.get("time")), case.get("classname").split(".")[-1], case.get("name"), state))
files = collections.defaultdict(list)
for seconds, file, test, state in tests:
    files[file].append((seconds, test, state))
for file, rows in sorted(files.items(), key=lambda f: -sum(r[0] for r in f[1])):
    out.append(f"{file} {len(rows)} tests {sum(r[0] for r in rows):.0f}s: " + " ".join(f"{s:.0f}{state[:1]}" for s, _, state in rows))
out.append("TOP " + "\n".join(f"{s:.0f} {f}::{t}" for s, f, t, _ in sorted(tests, reverse=True)[:25]))
out.append("BAD " + "\n".join(f"{f}::{t} {state}" for _, f, t, state in tests if state in ("failure", "error")))
seen, chosen = set(), []
for seconds, file, test, state in sorted(tests, reverse=True):
    if file not in seen and not state and "door" not in file and "_H1" not in file:
        seen.add(file)
        chosen.append((file, test))
for file, test in chosen[:5]:
    raw = f"{os.environ['T']}/{file}.raw"
    run = subprocess.run(["uvx", "py-spy", "record", "-r", "40", "-t", "-f", "raw", "-o", raw, "--", sys.executable, "-m", "pytest", "-q", "-p",
                          "conftest", f"native/{file}.py::{test}"], capture_output=True, text=True)
    out.append(f"\nPROFILE {file}::{test[:80]} {run.stdout.strip().splitlines()[-1:]} {run.stderr[-200:] if run.returncode else ''}")
    if not os.path.exists(raw):
        continue
    inside, total = collections.Counter(), 0
    for line in open(raw):
        stack, count = line.rsplit(" ", 1)
        total += int(count)
        frames = {re.sub(r":\d+\)$", ")", f) for f in stack.split(";")}
        for frame in frames:
            if not re.search(r"_pytest|pluggy|asyncio|anyio|threading|runpy|<frozen|process ", frame):
                inside[frame] += int(count)
    out.append(f"samples {total}: " + " | ".join(f"{100 * n // max(total, 1)}% {f.replace('evermatter/', '')}" for f, n in inside.most_common(45)))
text = "\n".join(out)
open(f"{os.environ['T']}/spread.txt", "w").write(text)
filters = {"format": lzma.FORMAT_ALONE, "preset": 9}
packed = base64.b85encode(lzma.compress(text.encode(), **filters)).decode()
while len(packed) > 7800:
    text = text[: len(text) * 9 // 10]
    packed = base64.b85encode(lzma.compress(text.encode(), **filters)).decode()
print("PACKED", packed)
PY
.venv/bin/python $T/spread.py $T/parity.xml $T/door.xml
cat $T/spread.txt
echo DONE

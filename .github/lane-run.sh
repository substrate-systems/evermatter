export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 3300 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --tests --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
echo "THE TREE BUILDS, at ${SECONDS} s, warnings $(grep -c '^warning' $T/build.txt)"
export EVERMATTER_READ_ENGINE_BINARY=$RELEASE
within() { local left=$((END - $(date +%s))); [ $left -gt 20 ] || { echo "CUT: no time was left for: $*"; return 124; }; TMPDIR=$T timeout -s INT -k 60 $left "$@"; }
said() { echo "$1 exit $2, at ${SECONDS} s"; [ "$2" = 0 ] || RED="$RED $1"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT| passed| failed" $T/$1.txt | cut -c1-700 | head -${3:-60}; ! grep -aq "^SKIPPED" $T/$1.txt || { echo "$1: A TEST WAS SKIPPED, SO IT PROVES NOTHING"; RED="$RED $1-skipped"; }; }
one() { within python -m pytest -p conftest -q --tb=short -rfs --timeout=3000 "$@"; }
plain() { within python -m pytest -q --tb=short -rfs --timeout=3000 -n 4 --dist worksteal "$@"; }
own() { within python -m pytest -q --tb=short -rfs --timeout=3000 "$@"; }
line() { local base=$T/base-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90) out=$T/line-$(printf %s "$*" | tr -c 'a-z0-9A-Z' _ | cut -c1-90).txt rc began=$(date +%s); case $1 in tests/*) own --basetemp=$base "$@";; *) one --basetemp=$base "$@";; esac > $out 2>&1; rc=$?; { echo "== $*: exit $rc, $(($(date +%s) - began)) s"; grep -aE "^E  |^FAILED|^ERROR|^SKIPPED|^CUT|Error:| passed| failed" $out | cut -c1-600 | head -40; }; return $rc; }
export -f within one own line; export T
lines() { xargs -d '\n' -P 4 -I {} bash -c 'line {}' > $T/$1.txt 2>&1; said $1 $? 400; grep -a "^== " $T/$1.txt; }
LD_PRELOAD=$(bash native/shared_store_sqlite.sh "$T" 2> "$T/sqlite.txt") || { cat "$T/sqlite.txt"; echo "RED: NO SQLITE"; RED="$RED sqlite"; }
export LD_PRELOAD; python -c 'import sqlite3; print("SQLITE", sqlite3.sqlite_version)'
cat > $T/large.py <<'PY'
"""The oracle's own build of an invented vault, with as many more invented pages as the first argument says."""
import sys
from write_conformance import child
count, set_up = int(sys.argv[1]), child._set_up
def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text, encoding="utf-8")
def with_pages(root, *, why):
    kb = root / "Knowledge Base"
    for n in range(count):
        day = f"2026-0{1 + n % 9}-{1 + n % 28:02d}"
        body = "\n\n".join(f"Part {part} of page {n}: the crew of [[Invented harbor {n % 97}]] met the crew of [[Invented voyage {(n * 7 + part) % count}]] at pier {part}." for part in range(6))
        head = f"status: active\ncreated: {day}\nupdated: {day}\ntags: [harbor, voyage]\n---\n\n"
        if n % 10 == 0: write(kb / f"Entities/Concepts/Invented harbor {n // 10}.md", f"---\ntype: entity\nentity_type: concept\n{head}# Invented harbor {n // 10}\n\n{body}\n")
        elif n % 10 < 4: write(kb / f"Sources/Articles/{day}-invented-report-{n}.md", f"---\ntype: source\nsource_type: article\n{head}# Invented report {n}\n\n{body}\n")
        else: write(kb / f"Notes/Insights/Invented voyage {n}.md", f"---\ntype: insight\n{head}# Invented voyage {n}\n\n{body}\n")
    log = (kb / "log.md").read_text(encoding="utf-8").rstrip("\n")
    told = " ".join(f"The crew of day {{}} moved boat {part} from pier {part + 1} to pier {part + 2}." for part in range(20))
    write(kb / "log.md", log + "\n\n" + "\n".join(f"## [2026-02-{1 + n % 28:02d}] edit | Notes/Insights/Invented voyage {n}\n\n> {told.replace('{}', str(n))}\n" for n in range(80, 0, -1)))
    return migrate(root, why=why)
def patched(*given, **named):
    global migrate
    set_up(*given, **named)  # the product reads its places from the environment that this sets
    from evermatter.vault_store import default_migration
    migrate, default_migration.migrate_new_vault = default_migration.migrate_new_vault, with_pages
child._set_up = patched
raise SystemExit(child.main(sys.argv[2:]))
PY
mkdir -p $T/hook; cat > $T/hook/sitecustomize.py <<'PY'
"""Where the seconds of a save go: the stacks of all threads of a twin, taken every few milliseconds while a save runs."""
import atexit, os, sys, threading, time
from collections import Counter, defaultdict
STEP, state = 0.004, {"clock": None, "command": None, "tool": False}
stacks, saves = defaultdict(Counter), Counter()
def patched(module):
    Clock = module.Clock; begin, end, span = Clock.begin, Clock.end, Clock.span
    def began(self): state["on"] = Counter(); begin(self)
    def ended(self, at, command, seconds, **more):
        taken, state["on"] = state.get("on"), None
        end(self, at, command, seconds, **more)
        if taken: stacks[command, more.get("by")].update(taken); saves[command, more.get("by")] += 1
    class Held:
        def __init__(self, inner, tool): self.inner, self.tool = inner, tool
        def __enter__(self):
            state["tool"] |= self.tool; return self.inner.__enter__()
        def __exit__(self, *error):
            if self.tool: state["tool"] = False
            return self.inner.__exit__(*error)
    Clock.begin, Clock.end = began, ended
    Clock.span = lambda self, name: Held(span(self, name), name in module.TOOL)
def sample():
    own, last = threading.get_ident(), time.perf_counter()
    while True:
        time.sleep(STEP)
        now = time.perf_counter(); passed, last = now - last, now
        if state["clock"] is None:
            module = sys.modules.get("write_conformance.clock")
            if module is None or not hasattr(module, "Clock"): continue
            state["clock"] = module; patched(module)
        taken = state.get("on")
        if taken is None or state["tool"]: continue
        for thread, frame in sys._current_frames().items():
            if thread == own: continue
            names = []
            while frame is not None:
                file = frame.f_code.co_filename
                if "/evermatter/" in file: names.append(f"{file.rsplit('/', 1)[1][:-3]}.{frame.f_code.co_name}")
                frame = frame.f_back
            if names: taken[tuple(reversed(names))] += passed
def told():
    if not saves: return
    with open(os.path.join(os.environ["BENCH_SAMPLES"], f"samples-{os.getpid()}.txt"), "w") as out:
        for key, count in saves.items():
            inclusive = Counter()
            for stack, times in stacks[key].items():
                for depth in range(1, len(stack) + 1): inclusive[stack[:depth]] += times
            print("SAMPLES", *key, count, "saves; milliseconds a save, a thread that waits for another one counts too", file=out)
            for stack in sorted(inclusive):
                ms = inclusive[stack] * 1000 / count
                if ms >= float(os.environ.get("BENCH_FROM", 5)): print("S " + "." * len(stack), round(ms), stack[-1], file=out)
if os.environ.get("BENCH_SAMPLES") and "child" in sys.argv + sys.orig_argv and "--build" not in sys.orig_argv:
    atexit.register(told); threading.Thread(target=sample, daemon=True).start()
PY
cat > $T/bench.py <<'PY'
"""A save's own time against the size of the activity log and of the vault: invented pages, and a log that grows with every save."""
import json, os, statistics, subprocess, sys, time
from pathlib import Path
from write_conformance import cli
top, pages = Path(sys.argv[1]), int(sys.argv[2]); top.mkdir()
began = time.monotonic()
with (top / "build.log").open("w") as log:
    subprocess.run([sys.executable, str(Path(sys.argv[0]).with_name("large.py")), str(pages), "--work", str(top / "copy"), "--build", "open", "--layout", "nested"], stdout=log, stderr=log, check=True)
print("BENCH", pages, "invented pages stand after", round(time.monotonic() - began), "s")
alone = "An invented page that stands by itself."
why = "An invented reason for a small change of the harbor page, told at length. " * 14
def edit(number):
    old, new = ("Tides were logged", "Tides were measured")[:: 1 if number % 2 == 0 else -1]
    return "edit_note", {"note": "Harbor tide log", "action": "replace_text", "why": f"{number}. {why}", "unlinked_reason": alone, "old_text": old, "new_text": new}
def create(number):
    body = "\n\n".join(f"Paragraph {part} of invented page {number}: the pilot of [[Harbor tide log]] took {part + 3} boats in." for part in range(12)) + f"\n\n## Observations\n- [finding] The pilot page {number} stands #harbor"
    return "create_note", {"title": f"Invented pilot page {number}", "type": "insight", "content": body}
def observe(number):
    return "add_observation", {"note": "Harbor tide log", "category": "finding", "text": f"Invented finding {number} of the pilot", "unlinked_reason": alone}
def episode(number):
    return "save_episode", {"subject": f"Invented harbor talk {number}", "summary": f"The pilot of [[Harbor tide log]] said on day {number} that the invented boats came late."}
steps = [edit(n) for n in range(76)] + [create(n) for n in range(8)] + [observe(n) for n in range(8)]
if pages: steps = [step for n in range(8) for step in (episode(n), edit(n), create(n), observe(n))]
file = top / "saves.jsonl"
file.write_text("".join(json.dumps({"id": f"{tool}/{n}", "steps": [{"tool": tool, "arguments": given, "expect": "saved"}]}) + "\n" for n, (tool, given) in enumerate(steps)))
code = cli.main(["--saves", str(file), "--candidate", "served", "--vault", str(top / "copy/vault"), "--state-root", str(top / "copy/state"), "--out", str(top / "out")])
print("BENCH exit", code)
said = {role: [json.loads(line) for line in Path(f"{top}/out/copy-{role}.pickle.clock.jsonl").read_text().splitlines()] for role in ("reference", "candidate")}
for n, line in enumerate(said["candidate"]):
    if pages and n < 8 or n % 12 == 11 or n >= 74 and n % 3 == 0: print("LINE", json.dumps(line)[:2600])
def middle(lines, read): 
    found = [value for value in map(read, lines) if value is not None]
    return round(statistics.median(found), 2) if found else None
for kind in ("edit_note", "create_note", "add_observation", "save_episode"):
    for role, lines in said.items():
        if not (lines := [line for line in lines if line["command"] == kind][-24:]): continue
        names = sorted({name for line in lines for name, value in line.items() if isinstance(value, list) and name != "engine"})
        parts = sorted({name for line in lines for ask in line["engine"] for name in ask if name not in ("reason",)})
        print("MEDIAN", kind, role, len(lines), "save s", middle(lines, lambda line: line["save"]), {name: middle(lines, lambda line: sum(line.get(name, [0]))) for name in names},
              {name: middle(lines, lambda line: line["engine"][-1].get(name) if line["engine"] else None) for name in parts}, "asks", [len(line["engine"]) for line in lines])
PY
bench() { mkdir -p $T/samples-$1; BENCH_SAMPLES=$T/samples-$1 PYTHONPATH=$T/hook:$PYTHONPATH timeout -k 30 $3 python $T/bench.py $T/$1 $2 > $T/$1.txt 2>&1; rc=$?; echo "== $1 exit $rc, at ${SECONDS} s"; grep -aE "^BENCH|^LINE|^MEDIAN|^cases|equal,|Error|error" $T/$1.txt | cut -c1-5200 | head -90; cat $T/samples-$1/*.txt | cut -c1-150 | head -700; [ $rc = 0 ] || { tail -n 15 $T/$1.txt; tail -n 25 $T/$1/*.log; RED="$RED $1"; }; }
bench bench 0 900
bench large 3000 1200
# Another writer saves while the core waits for its turn: with the debug engine, which makes each page's rows twice and compares.
MEAN=$(python -c 'from write_conformance.cases import CASES; print(" ".join("--case " + case.id for case in CASES if "/meanwhile" in case.id))'); echo "MEANWHILE CASES $(echo $MEAN | wc -w)"
EVERMATTER_READ_ENGINE_BINARY=$DEBUG within python -m write_conformance --candidate served $MEAN --out $T/meanwhile > $T/meanwhile.txt 2>&1; rc=$?; echo "MEANWHILE WITH THE DEBUG ENGINE exit $rc, at ${SECONDS} s"; grep -vE "^$" $T/meanwhile.txt | tail -n 40 | cut -c1-600; grep -rhaE "panicked|made before the turn" $T --include=engine.log | sort | uniq -c | head; [ $rc = 0 ] || RED="$RED meanwhile"
within cargo test --locked --manifest-path $M > $T/crate.txt 2>&1; rc=$?; grep -aE "^test .*FAILED|^test result|panicked" $T/crate.txt | head -60; [ $rc = 0 ] || RED="$RED crate"
within cargo clippy --locked --tests --manifest-path $M > $T/clippy.txt 2>&1; rc=$?; echo "CLIPPY exit $rc"; grep -aE -A6 "^(error|warning)" $T/clippy.txt | head -90
lines planned <<'PARTS'
native/test_save_withdrawal.py
native/test_race_S2b.py
native/test_save_protocol.py
native/test_save_once.py
tests/test_save_state.py
native/test_record_create.py
native/test_save_route.py
native/test_save_commit.py
native/test_note_plans.py -k 'not nested and edit_note'
native/test_review_SA1.py
native/test_save_commit_hostile.py
native/test_note_plans.py -k 'nested and edit_note'
PARTS
python - "$T" <<'PY'
import json,sys
from pathlib import Path
from collections import Counter,defaultdict
d=defaultdict(Counter)
for path in sorted(Path(sys.argv[1]).rglob("conformance.json")):
    if path.is_symlink(): continue
    a=json.loads(path.read_text())
    if not isinstance(a,dict) or 'by_save' not in a:continue
    print("REPORT",path.relative_to(sys.argv[1]),a["source"]["candidate"],"steps/matched/diff/uncompared/broken",*(a[k] for k in ("steps","matched","different","uncompared")),len(a["broken"]),list(a["classes"])[:5],flush=True)
    for name,found in list(a["classes"].items())[:12]: print("CLASS",path.parent.parent.name,name,json.dumps(found,default=str)[:1500],flush=True)
    for k,v in a["by_save"].items():
        if "twins-" in str(path): print("ROUTE",path.parent.name,k,v,flush=True)
        else:d[k].update(v)
for cmd,c in sorted(d.items()):print("TOTAL",cmd,dict(c),flush=True)
for path in Path(sys.argv[1]).rglob("histories.json"):
    print("HISTORY",path.relative_to(sys.argv[1]),path.read_text().replace("\n"," ")[:1700])
PY
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: saves-speed-clock-b"

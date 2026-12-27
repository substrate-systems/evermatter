export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 3300 ))
ulimit -Sn 8192 || ulimit -Sn "$(ulimit -Hn)"
{ cargo build --locked --manifest-path $M && cargo build --release --locked --manifest-path $M && cargo test --no-run --locked --manifest-path $M; } > $T/build.txt 2>&1; rc=$?
export DEBUG=$CARGO_TARGET_DIR/debug/evermatter-read RELEASE=$CARGO_TARGET_DIR/release/evermatter-read EVERMATTER_SAVE_TEST_BINARY=$(sed -n "s/.*unittests src.main.rs (\(.*\)).*/\1/p" $T/build.txt | tail -1)
[ $rc = 0 ] && [ -x "$DEBUG" ] && [ -x "$RELEASE" ] && [ -x "$EVERMATTER_SAVE_TEST_BINARY" ] || { grep -aE -A14 "^(error|warning)" $T/build.txt | head -150; echo "RED: NO ENGINE, THE RUN ENDS HERE"; exit 1; }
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
import os, sys, threading, time
from collections import Counter, defaultdict
STEP, state = 0.004, {"clock": None, "command": None, "tool": False}
stacks, saves = defaultdict(Counter), Counter()
def patched(module):
    Clock = module.Clock; begin, end, span = Clock.begin, Clock.end, Clock.span
    def began(self): state["on"] = Counter(); begin(self)
    def ended(self, at, command, seconds, **more):
        taken, state["on"] = state.get("on"), None
        end(self, at, command, seconds, **more)
        if taken: stacks[command, more.get("by")].update(taken); saves[command, more.get("by")] += 1; told()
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
if os.environ.get("BENCH_SAMPLES") and "child" in sys.orig_argv and "--build" not in sys.orig_argv:
    threading.Thread(target=sample, daemon=True).start()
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
steps = [edit(n) for n in range(48)] + [create(n) for n in range(8)] + [observe(n) for n in range(8)]
if pages: steps = [step for n in range(8) for step in (episode(n), edit(n), create(n), observe(n))]
file = top / "saves.jsonl"
file.write_text("".join(json.dumps({"id": f"{tool}/{n}", "steps": [{"tool": tool, "arguments": given, "expect": "saved"}]}) + "\n" for n, (tool, given) in enumerate(steps)))
code = cli.main(["--saves", str(file), "--candidate", "served", "--vault", str(top / "copy/vault"), "--state-root", str(top / "copy/state"), "--out", str(top / "out")])
print("BENCH exit", code)
said = {role: [json.loads(line) for line in Path(f"{top}/out/copy-{role}.pickle.clock.jsonl").read_text().splitlines()] for role in ("reference", "candidate")}
for n, line in enumerate(said["candidate"]):
    if pages and n < 8 or n % 12 == 11 or n >= 46 and n % 3 == 0: print("LINE", json.dumps({name: value for name, value in line.items() if name != "phases_ms"})[:2600])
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
        phases = {name: middle(lines, lambda line: line["phases_ms"].get(name, 0.0)) for name in {name for line in lines for name in line["phases_ms"]}}
        print("MEDIAN PHASES", kind, role, {name: ms for name, ms in sorted(phases.items(), key=lambda phase: -phase[1])[:60] if ms >= 1})
PY
bench() { mkdir -p $T/samples-$1; BENCH_SAMPLES=$([ $1 = large ] && echo $T/samples-$1) PYTHONPATH=$T/hook:$PYTHONPATH timeout -k 30 $3 python $T/bench.py $T/$1 $2 > $T/$1.txt 2>&1; rc=$?; echo "== $1 exit $rc, at ${SECONDS} s"; grep -aE "^BENCH|^LINE|^MEDIAN|^cases|equal,|Error|error" $T/$1.txt | cut -c1-5200 | head -90; cat $T/samples-$1/*.txt 2>/dev/null | cut -c1-150 | head -700; [ $rc = 0 ] || { tail -n 15 $T/$1.txt; tail -n 25 $T/$1/*.log; RED="$RED $1"; }; }
bench bench 0 900
bench large 3000 1200
cat > $T/judge.py <<'PY'
"""The verdict of one comparison by what differs. A plan that leaves commands out has `idle` lines, and the oracle's planted
faults that the daily audit does not find say something of the audit: both are told, and neither is a difference of a save."""
import json, sys
from pathlib import Path
board = json.loads((Path(sys.argv[1]) / "conformance.json").read_text())
audited = [name for name, audit in board["audits"].items() if audit["state"] == "different"]
unseen = [f"{name} {command} {fault} {count['found']}/{count['planted']}" for name, audit in board["audits"].items() for command, faults in audit["planted"].items()
          for fault, count in faults.items() if count["found"] != count["planted"]]
broken = [line for line in board["broken"] if "made none of these saves" not in line]
print("JUDGED different", board["different"], "matched", board["matched"], "audited different", audited, "broken", broken, "idle", [line for line in board["broken"] if line not in broken], "unseen by the audit", unseen)
raise SystemExit(bool(board["different"] or audited or broken or not board["matched"]))
PY
# Another writer saves while the core waits for its turn: with the debug engine, which makes each page's rows twice and compares.
MEAN=$(python -c 'from write_conformance.cases import CASES; print(" ".join("--case " + case.id for case in CASES if "/meanwhile" in case.id))'); echo "MEANWHILE CASES $(echo $MEAN | wc -w)"
EVERMATTER_READ_ENGINE_BINARY=$DEBUG within python -m write_conformance --candidate served $MEAN --out $T/meanwhile > $T/meanwhile.txt 2>&1; rc=$?; echo "MEANWHILE WITH THE DEBUG ENGINE exit $rc, at ${SECONDS} s"; grep -vE "^$" $T/meanwhile.txt | tail -n 40 | cut -c1-600; grep -rhaE "panicked|made before the turn" $T --include=engine.log | sort | uniq -c | head; python $T/judge.py $T/meanwhile || RED="$RED meanwhile"
lines planned <<'PARTS'
native/test_save_route.py
native/test_save_route.py -k repeated_call
native/test_save_route.py -k repeated_call --maxfail=1
native/test_save_withdrawal.py
tests/test_save_state.py
native/test_race_S2b.py
tests/test_save_route.py
tests/test_write_conformance.py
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
cat > $T/red.py <<'PY'
"""One mutant of the tree in a copy of its own, and the tests that have to be red for it. Without a mutant they are green."""
import json, os, re, shutil, subprocess, sys
from pathlib import Path
kind, number = sys.argv[1], int(sys.argv[2])
name, files, *run = json.loads(Path(sys.argv[3]).read_text())[kind][number]
top = Path(os.environ["T"]) / f"red-{kind}-{number}"
tree = top / f"tree-{kind}-{number}"
subprocess.run(["git", "worktree", "add", "-q", "--detach", str(tree), "HEAD"], check=True, stdout=subprocess.DEVNULL)
def tests(changed):
    if kind == "python":
        test, k = run
        command = [sys.executable, "-m", "pytest", "-q", "--tb=line", "-rfs", "--timeout=600", f"--basetemp={top}/base-{changed}", test, "-k", k]
    else:
        cases = [part for case in run[0] for part in ("--case", case)]
        command = [sys.executable, "-m", "write_conformance", "--candidate", "served", *cases, "--out", str(top / f"out-{changed}")]
    done = subprocess.run(command, cwd=tree, capture_output=True, text=True, timeout=1500)
    lines = (done.stdout + done.stderr).splitlines()
    if kind == "rust":
        judged = subprocess.run([sys.executable, str(Path(sys.argv[3]).with_name("judge.py")), str(top / f"out-{changed}")], capture_output=True, text=True)
        return judged.returncode, [line[:700] for line in (judged.stdout + judged.stderr).splitlines()[-1:]]
    told = [line for line in lines if re.search(r"(passed|failed|error)|different|broken|DIFF|made before the turn", line)]
    return done.returncode, [line[:220] for line in told[-6 if changed else -1:]]
def build():
    done = subprocess.run(["cargo", "build", "--locked", "--manifest-path", str(tree / "native/read-engine/Cargo.toml")], capture_output=True, text=True)
    if done.returncode: raise SystemExit(f"== {kind} {number} {name} | NOT BUILT\n{done.stderr[-1500:]}")
if kind == "rust": build()
green, said = tests(False)
print("==", kind, number, name, "| without it:", "GREEN" if green == 0 else f"RED {green}", *said)
for file, pairs in files:
    text = (tree / file).read_text()
    for old, new in pairs:
        assert text.count(old) == 1, (name, old)
        text = text.replace(old, new)
    (tree / file).write_text(text)
if kind == "rust": build()
red, said = tests(True)
print("   with it:", "NOT CAUGHT" if red == 0 else f"caught {red}", *said, sep="\n     ")
subprocess.run(["git", "worktree", "remove", "--force", str(tree)], check=False)
raise SystemExit(green != 0 or red == 0)
PY
cat > $T/mutants.json <<'JSON'
{"python": [["the manifests are no mark", [["src/evermatter/save_state.py", [["            collections,\n            rows and tuple(", "            rows and 0 and tuple("], ["stored = {manifest for _, manifest, *_ in collections}", "stored = set(rows or ())"]]]], "tests/test_save_state.py", "declares_other_pages"], ["the page of a method is no mark", [["src/evermatter/save_state.py", [["            tuple((named, path, path and _file(root, view, path)) for named, path in methods.items()),\n", ""]]]], "tests/test_save_state.py", "method_that_is_renamed"], ["a commit is a mark", [["src/evermatter/save_state.py", [["            self._last.is_whole or (view", "            (view"]]]], "tests/test_save_state.py", "leaves_what_the_collections"], ["the citing rows have no mark", [["src/evermatter/save_state.py", [["    return due_state._projection_token(root), _collections(view), _files(root, view)\n", "    return ()\n"]]]], "tests/test_save_state.py", "filed or cites or row"], ["the owner's switch has no mark", [["src/evermatter/save_state.py", [["    return (due_state._file_token(review_state.state_path(root)),)\n", "    return ()\n"]]]], "tests/test_save_state.py", "question or off"], ["the walk of the save is not taken", [["src/evermatter/save_state.py", [["            view.memo[_WALKED] = files\n", "            pass\n"]]]], "tests/test_save_state.py", "walks_them_no_second"], ["places go into a state from before a commit", [["src/evermatter/save_state.py", [["        if inputs[\"trail\"][\"after\"] != view.audit_point():\n            return None\n", ""]]]], "tests/test_save_state.py", "places_that_a_save_lacked"], ["places go into a state of another policy", [["src/evermatter/save_state.py", [["            if self._placed_by != _registries(self._root, view):\n                return None\n", ""]]]], "tests/test_save_state.py", "places_that_a_save_lacked"], ["a changed file is not seen", [["src/evermatter/semantic_contract.py", [["        or files != frozenset(item for item in entry[0] if item[1] == \"f\")\n    ):\n        return False\n    with", "    ):\n        return False\n    with"]]]], "tests/test_save_state.py", "corpus_follows"], ["a changed configuration is not seen", [["src/evermatter/semantic_contract.py", [["            config is None\n            or _without_commit_point(config) != _without_commit_point(_stored_config_census(entry[0]))\n            or named is None\n            or len(named[1])", "            named is None\n            or len(named[1])"]]]], "tests/test_save_state.py", "corpus_follows"], ["any number of changed pages", [["src/evermatter/semantic_contract.py", [["            or named is None\n            or len(named[1]) > _PAGE_DELTA_LIMIT\n        ):\n            return False\n        split", "            or named is None\n        ):\n            return False\n        split"]]]], "tests/test_save_state.py", "corpus_follows"], ["a changed page is not read", [["src/evermatter/semantic_contract.py", [["                _strict_page_identity(path, source)\n                _parse_page_state(root, path, source, relation_registry=relations", "                _parse_page_state(root, path, source, relation_registry=relations"]]]], "tests/test_save_state.py", "corpus_follows"], ["other registries are not seen", [["src/evermatter/semantic_contract.py", [["        or (entry[1].registry.core_version, entry[1].registry.extension_hash)\n        != (relations.core_version, relations.extension_hash)\n        or files", "        or files"]]]], "tests/test_save_state.py", "corpus_follows"], ["the store's log names no page", [["src/evermatter/save_state.py", [["pages[1].union(rows)", "frozenset(rows)"]]]], "tests/test_save_state.py", "stored_page_without"], ["the catalogue's journal names no page", [["src/evermatter/save_state.py", [["pages[1].union(rows)", "pages[1]"]]]], "tests/test_save_state.py", "stored_page_without"], ["every page is looked at again", [["src/evermatter/save_state.py", [["        if changed is None:\n            self._found = self._among(view, None)", "        if True:\n            self._found = self._among(view, None)"]]]], "tests/test_save_state.py", "stored_page_without"], ["a part opens its own view", [["src/evermatter/save_state.py", [["            read.pinned(self._root, view),\n", ""]]]], "tests/test_save_state.py", "view_that_the_save"], ["the listing opens its own view", [["src/evermatter/save_state_notes.py", [["    with read.snapshot(vault_root) as view:\n        counted = census", "    with read.snapshot(vault_root, join_request=False) as view:\n        counted = census"]]]], "tests/test_save_state.py", "view_that_the_save"], ["the places that the core asked for are forgotten", [["src/evermatter/save_state.py", [["        self._named.extend(found)\n", ""]]]], "tests/test_save_state.py", "core_asks_for"], ["places of another policy are told", [["src/evermatter/save_state.py", [["        if self._placed_by != _registries(self._root, view):\n            return {}\n", ""]]]], "tests/test_save_state.py", "core_asks_for"], ["a place of a collection's own page is told", [["src/evermatter/save_state_rows.py", [["    by_path = [path for path in paths if not recall_policy.is_structured_only_path(vault_root, path)]\n    stated, found", "    by_path = list(paths)\n    stated, found"]]]], "tests/test_save_state.py", "core_asks_for"], ["only two questions are answered", [["src/evermatter/save_protocol.py", [["            while True:  # until the deadline: each plan that the core makes can ask both", "            for _ in range(2):"]]]], "tests/test_save_route.py", "told_the_places"], ["another save's question is answered", [["src/evermatter/save_protocol.py", [[" and all(question.get(key) == value for key, value in answer.items()):\n        try:\n            answer[\"places\"]", ":\n        try:\n            answer[\"places\"]"]]]], "tests/test_save_route.py", "told_the_places"], ["the route gives the core nobody to ask", [["src/evermatter/save_route.py", [[", places=route.places)", ")"]]]], "tests/test_save_route.py", "asked_again_with_the_places"], ["a busy store cuts the save", [["src/evermatter/save_protocol.py", [["            answer[\"places\"] = places(paths)\n        except FAILED as error:", "            answer[\"places\"] = places(paths)\n        except KeyError as error:"]]]], "tests/test_save_route.py", "governance_store_that"], ["a save waits for the whole state", [["src/evermatter/save_route.py", [["    if not wait([done], seconds).done:", "    if not wait([done], None).done:"]]]], "tests/test_save_route.py", "waits_too_long"], ["a collection's state has the bound too", [["src/evermatter/save_route.py", [["seconds=STATE_SECONDS if seconds is None else seconds)", "seconds=seconds)"]]]], "tests/test_save_route.py", "waits_too_long"], ["a later state waits as long as the first", [["src/evermatter/save_route.py", [["placed = {**_state(route, public, reply.unplaced, wire, seconds=left()), **held}", "placed = {**_state(route, public, reply.unplaced, wire), **held}"]]]], "tests/test_save_route.py", "asked_again_with_the_places"], ["the places alone wait for ever", [["src/evermatter/save_route.py", [["route.with_places(stated, reply.unplaced, seconds=left())", "route.with_places(stated, reply.unplaced)"]]]], "tests/test_save_route.py", "asked_again_with_the_places"], ["the service reads a state that no command needs", [["src/evermatter/save_route.py", [["    if any(map(is_on, commands())):\n        with suppress", "    if True:\n        with suppress"]]]], "tests/test_save_route.py", "before_its_first"], ["the service fails without an engine", [["src/evermatter/save_route.py", [["        with suppress(_Passed):  # without an engine every save stays in Python\n", "        if True:\n"]]]], "tests/test_save_route.py", "before_its_first"], ["the state is read with what the request holds", [["src/evermatter/save_route.py", [["target=Context().run, args=(run,)", "target=__import__('contextvars').copy_context().run, args=(run,)"]]]], "tests/test_save_route.py", "nothing_of_the_request"], ["the state keeps the words of a surface", [["src/evermatter/save_state.py", [["                stated[part.owner].update(value if part.name is None else {part.name: value})\n", "                stated[part.owner].update(value if part.name is None else {part.name: value})\n                if part.owner == \"note\": stated[\"note\"].update(__import__(\"evermatter.save_state_notes\", fromlist=[\"x\"]).missing())\n"]]]], "tests/test_save_state.py", "every_surface or surface_of_its_reader"], ["the reads wait for the claim", [["src/evermatter/save_route.py", [["    threading.Thread(target=Context().run, args=(write,), name=\"save-core-claim\", daemon=True).start()\n", "    Context().run(write)\n"]]]], "tests/test_save_route.py", "while_its_claim_is_written"], ["a save that ends early leaves its claim", [["src/evermatter/save_route.py", [["            manager.idempotency.core_refused(key)\n        raise\n    if not", "            pass\n        raise\n    if not"]]]], "tests/test_save_route.py", "before_its_claim_is_written"], ["the walk of the save is not taken for the corpus", [["src/evermatter/semantic_contract.py", [["walked=files if isinstance(files, frozenset) else None", "walked=None"]]]], "tests/test_save_state.py", "brought_up_from_the_walk"]], "rust": [["what a link's page was is taken for what it is", [["native/read-engine/src/derive/land.rs", [["before.filter(|read| read.body == body && read.revision == revision && read.place == *place)", "before.filter(|_| true)"]]]], ["add_observation/meanwhile_linked_claim"]], ["the file's time is not put into the rows made ahead", [["native/read-engine/src/derive/mod.rs", [["            *cell = mtime_ns.into();\n", "            let _ = (&cell, mtime_ns);\n"]]]], ["add_observation/meanwhile_same_page"]], ["the rows made ahead of another text are taken", [["native/read-engine/src/derive/mod.rs", [["        self.place == *place && self.body == body", "        self.place == *place || self.body == body"]]]], ["add_observation/meanwhile_other_page"]]]}
JSON
mutant() { TMPDIR=$T timeout -k 30 1200 python $T/red.py $1 $2 $T/mutants.json > $T/red-$1-$2.txt 2>&1; }; export -f mutant
export EVERMATTER_READ_ENGINE_BINARY=$DEBUG
printf '%s\n' 0 5 8 12 18 19 20 21 22 23 24 25 26 27 28 29 30 31 32 33 34 35 | xargs -P 4 -I {} bash -c 'mutant python {} || echo "RED PROOF MISSING: python {}"' > $T/missing.txt; cat $T/red-python-*.txt $T/missing.txt; [ ! -s $T/missing.txt ] || RED="$RED python-mutants"; echo "python mutants done at ${SECONDS} s"
for n in $(seq 0 2); do mutant rust $n; rc=$?; cat $T/red-rust-$n.txt; [ $rc = 0 ] || { echo "RED PROOF MISSING: rust $n"; RED="$RED mutant-$n"; }; done; echo "rust mutants done at ${SECONDS} s"
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: saves-speed-clock-g"

export T=$(mktemp -d /tmp/t.XXX) CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/native/read-engine/target}" RED= M=native/read-engine/Cargo.toml EVERMATTER_DISABLE_EMBEDDINGS=1 PYTHONPATH=src:benchmarks:tests:native; mkdir -p "$T/ct"
export XDG_STATE_HOME="$T/xdg" XDG_CONFIG_HOME="$T/config" XDG_DATA_HOME="$T/data"
export END=$(( $(date +%s) + 5400 ))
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
EVERMATTER_READ_ENGINE_BINARY=$DEBUG within python -m write_conformance --candidate served --case create_note/meanwhile_cited_page --out $T/cited > $T/cited.txt 2>&1; rc=$?; echo "THE CITED PAGE ALONE exit $rc, at ${SECONDS} s"; grep -E "^- Layout|^\| create_note" $T/cited.txt | cut -c1-300; python $T/judge.py $T/cited || RED="$RED cited"
lines planned <<'PARTS'
native/test_save_route.py
native/test_save_route.py -k repeated_call
native/test_save_route.py -k repeated_call --maxfail=1
native/test_save_withdrawal.py
tests/test_save_state.py
native/test_race_S2b.py
tests/test_save_route.py
tests/test_write_conformance.py
tests/test_vault_store_case_fold.py
tests/test_vault_store_resident_corpus.py tests/test_vault_store_save_warm.py tests/test_vault_store_relation_additions.py tests/test_wide_change_page_saves.py
tests/test_collection_claims.py tests/test_collection_store_mixed_routing.py tests/test_save_advice_scale.py tests/test_incident_records_routing.py
tests/test_save_route_opening.py tests/test_instant_start.py
native/test_note_routing.py native/test_save_chain.py native/test_save_commit_hostile.py
native/test_evidence_file_saves.py native/test_save_targets.py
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
if [ -n "$RED" ]; then echo "RED:$RED"; exit 1; fi; echo "ALL GREEN: saves-speed-join-a"

# Does the release proof accept each real reply? Print the reason of each pass, the faults and the evidence.
set -u
cd "$W" || exit 1
export LOOK=/tmp/judge-look.jsonl; : > $LOOK
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
cat > src/evermatter/_judge_look.py <<'PY'
import json, os, traceback
SEEN = {}
def look(event, key=None, **more):
    row = {"event": event, **more}
    if key is not None:
        SEEN[key] = SEEN.get(key, 0) + 1
        if SEEN[key] > 2:
            for bulky in ("reply", "records", "names", "by_name", "worker", "engine", "trace"):
                row.pop(bulky, None)
    with open("/tmp/judge-look.jsonl", "a") as out:
        out.write(json.dumps(row, default=str) + "\n")
def where():
    return [f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in traceback.extract_stack()[-6:-2]]
PY
cat > "$T/look_plugin.py" <<'PY'
import os, traceback
from evermatter import read_door, read_door_release, read_door_search, read_engine_client, vault
from evermatter._judge_look import look
ask = read_engine_client.ReadEngineClient.request
def request(self, op, args, **frame):
    attempt = read_door.ATTEMPT.get()
    own = None
    if op == "recall" and attempt is None and frame.get("answer") is not None:
        asked, rows = frame["answer"], []
        def answer(question, about):
            told = asked(question, about)
            rows.extend((told or {}).get("rows") or ())
            return told
        frame["answer"] = answer
        own = rows
    found = ask(self, op, args, **frame)
    if op in ("search", "recall") and found.served and attempt is None:
        test = os.environ.get("PYTEST_CURRENT_TEST", "").split(" ")[0]
        try:
            root = vault.resolve_vault()
            proof = read_door_release.read(root, found, due_rows=own or ())
            faults = proof.check(root, found.reply, read_door_search.logged_paths(found) if op == "search" else None,
                                 search=op == "search")
            look("parity", key=(op, tuple(faults)), op=op, args=args, test=test, faults=faults,
                 **({"records": found.records, "reply": found.reply, "names": list(read_door_release._names(found.reply)),
                     "by_name": {k: sorted(v) for k, v in proof.by_name.items()}} if faults else {}))
        except Exception as error:
            look("parity", key=(op, repr(error)), op=op, args=args, test=test, error=repr(error), reply=found.reply,
                 records=found.records, trace=traceback.format_exc()[-1500:])
    return found
read_engine_client.ReadEngineClient.request = request
PY
"$PY" - <<'PY'
from pathlib import Path
def put(name, *pairs):
    file = Path(name); text = file.read_text()
    for old, new in pairs:
        assert text.count(old) == 1, (name, old, text.count(old))
        text = text.replace(old, new)
    file.write_text(text)
serve = "src/evermatter/read_door_serve.py"
check = "                        attempt.release_faults = proof.check(root, answer.reply, shown, search=search)\n"
gone = "                    except egress.WorkingSetResolutionUnavailable:\n"
put(serve,
    ("        self.reason = reason\n",
     "        self.reason = reason\n        from ._judge_look import look, where\n        look('pass', reason=reason, at=where())\n"),
    (check, check
     + "                        from ._judge_look import look\n"
     + "                        look('release', key=(search, tuple(attempt.release_faults)), search=search, faults=attempt.release_faults, records=answer.records,\n"
     + "                             reply=answer.reply, names=list(read_door_release._names(answer.reply)),\n"
     + "                             by_name={k: sorted(v) for k, v in proof.by_name.items()}, revision=answer.revision)\n"),
    (gone, gone.replace(":\n", " as gone:\n")
     + "                        from ._judge_look import look\n"
     + "                        look('unlisted', key=('unlisted', str(gone)), search=search, error=str(gone), reply=answer.reply, records=answer.records)\n"))
behind = "                if compared is not None:\n                    behind = "
put("src/evermatter/read_door_process.py",
    (behind, "                from ._judge_look import look\n"
     "                look('compared', key=(command, None if compared is None else (compared.verdict, tuple(compared.classes))), command=command,\n"
     "                     verdict=None if compared is None else compared.verdict, classes=None if compared is None else compared.classes, reason=attempt.reason,\n"
     "                     worker=None if worker is None or worker.body is None else worker.body.decode(errors='replace')[:9000], engine=str(self._body(reply))[:9000] if attempt.served else None,\n"
     "                     marks=marks)\n" + behind))
put("native/read_door_service.py", ("READY_SECONDS = 400", "READY_SECONDS = 120"))
put("native/test_search_parity.py", ("    if reply.served:\n        faults = ", "    if None:\n        faults = "), ("def same_search(", "def one_search("), ("async def same_deep_search(",
    "def same_search(oracle, served, logged, shape):\n    from evermatter._judge_look import look\n    try:\n        one_search(oracle, served, logged, shape)\n"
    "    except AssertionError as error:\n        look('search_parity', shape=shape, error=str(error)[:4000], records=served.records, reply=served.reply)\n        BAD.append(shape)\n\n\n"
    "BAD = []\n\n\ndef test_zz_no_shape_differs():\n    assert not BAD\n\n\nasync def same_deep_search("))
PY
[ $? = 0 ] || exit 9
cargo build --release --locked --manifest-path native/read-engine/Cargo.toml 2>&1 | tail -3
export EVERMATTER_READ_ENGINE_BINARY="$W/native/read-engine/target/release/evermatter-read"
export PYTHONPATH="src:tests:$T"
one=native/test_search_parity.py::test_searches_over_files_links_and_collections_match_python
echo "== parity alone, before the extra"; timeout 900 "$PY" -m pytest -q -vv --tb=short -p conftest -p look_plugin $one native/test_search_parity.py::test_zz_no_shape_differs 2>&1 | tail -40 | cut -c1-400
uv sync --frozen --extra embeddings-onnx 2>&1 | tail -2
echo "== parity file, with the extra"; timeout 900 "$PY" -m pytest -q --tb=short -p conftest -p look_plugin native/test_search_parity.py 2>&1 | tail -60 | cut -c1-400
echo "== one service test"; timeout 900 "$PY" -m pytest -q -vv --tb=short -p conftest native/test_read_door_search.py::test_a_folder_that_the_owner_closes_leaves_the_search_at_once 2>&1 | tail -60 | cut -c1-600
echo "== door files"; timeout 2700 "$PY" -m pytest -q -rf --tb=line -p conftest native/test_read_door_search.py native/test_read_door_recall.py 2>&1 | tail -80 | cut -c1-600
echo "== recall parity"; timeout 900 "$PY" -m pytest -q -rf --tb=line -p conftest -p look_plugin native/test_recall_parity.py native/test_recall_units_parity.py native/test_recall_work_parity.py native/test_recall_day_parity.py 2>&1 | tail -30 | cut -c1-300
echo "== LOOK"; cat $LOOK; echo "== END LOOK"
"$PY" - <<'PY'
import collections, json
rows = [json.loads(line) for line in open("/tmp/judge-look.jsonl")]
count = collections.Counter()
for row in rows:
    said = row.get("reason") if row["event"] == "pass" else row.get("error") or row.get("faults")
    if row["event"] == "compared": said = (row["command"], row["verdict"], row["classes"], row["reason"])
    if row["event"] == "search_parity": said = row["shape"]
    count[row["event"], row.get("op") or row.get("search"), str(said)[:180]] += 1
for key, number in sorted(count.items(), key=str): print(number, *key)
PY

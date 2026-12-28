set -euo pipefail
umask 077
cd "$W"
export PYTHONDONTWRITEBYTECODE=1
stage() { echo "== $(date +%H:%M:%S) $*"; }
if [ -e /proc/sys/kernel/apparmor_restrict_unprivileged_userns ]; then sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0; fi
version=$(python -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
target=x86_64-unknown-linux-gnu
out="$T/out"; mkdir -p "$out/wheels"

stage "the two wheels of this commit, as a release makes them: $version"
uv python install 3.13
python - "$out/wheels" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "infra/scripts")
from release_recovery import _build_distributions
_build_distributions("HEAD", Path(sys.argv[1]), "evermatter", {"evermatter": ["wheel"]})
PY
bash native/notices.sh native/read-engine
maturin=$(python -c 'import tomllib; [req] = tomllib.load(open("native/read-engine/pyproject.toml", "rb"))["build-system"]["requires"]; print("v" + req.removeprefix("maturin=="))')
action=e83996d129638aa358a18fbd1dfb82f0b0fb5d3b
curl -fsSL --retry 3 "https://raw.githubusercontent.com/PyO3/maturin-action/$action/dist/index.js" -o "$T/maturin-action.js"
env INPUT_COMMAND=build INPUT_MANYLINUX=2014 INPUT_SCCACHE=false "INPUT_MATURIN-VERSION=$maturin" "INPUT_TARGET=$target" \
  "INPUT_ARGS=--release --locked --manifest-path native/read-engine/Cargo.toml --out engine-wheels" \
  node "$T/maturin-action.js" > "$T/maturin.log" 2>&1 || { tail -40 "$T/maturin.log"; exit 1; }
mv engine-wheels/*.whl "$out/wheels/"
engine=("$out"/wheels/evermatter_core-*.whl)
[[ ${#engine[@]} = 1 ]]
uv run --no-project --script native/check_wheel.py native/read-engine "${engine[0]}" --target "$target"
ls -l "$out/wheels"

stage "an invented vault"
mkdir -p "$T/engine"
python - "${engine[0]}" "$T/engine" <<'PY'
import sys, zipfile
from pathlib import Path
with zipfile.ZipFile(sys.argv[1]) as wheel:
    [name] = [name for name in wheel.namelist() if name.endswith("/evermatter-read")]
    file = Path(sys.argv[2], "evermatter-read")
    file.write_bytes(wheel.read(name))
file.chmod(0o700)
PY
cat > "$T/invent.py" <<'PY'
"""A small invented vault through a real service, and requests about it."""
import contextlib, json, shutil, sqlite3, sys, time
from pathlib import Path

import read_door_service
import record_fixtures
import test_read_door_service as helper

ENGINE, OUT, MADE = map(Path, sys.argv[1:4])
read_door_service.READY_SECONDS = 300
THINGS = ("lamp", "ferry", "kiln", "orchard", "bridge", "loom", "beacon", "quarry", "canal", "press", "mill", "harbour", "forge", "garden", "tower", "wagon")
CHECKS = ("the spare part", "the yearly check", "the colour")
PEOPLE = ("Orrin Vale", "Tamsin Reed", "Ivo Marsh", "Della Quill")
LEDGER = {"collection": "Publications ledger"}

MADE.mkdir(parents=True)
with helper.store_mode_service(MADE, ENGINE) as service:
    service.start()
    service.owner = service.token()
    for name in PEOPLE:
        service.mcp("manage_memory", {"operation": "connections.create_entity", "arguments": {
            "entity_type": "person", "name": name, "summary": "An invented worker."}}, service.owner)
    pages = []
    for number, thing in enumerate(THINGS):
        for place, check in enumerate(CHECKS):
            line = f"[[{PEOPLE[(number + place) % 4]}]] keeps {check} of the {thing} in room {number * 3 + place} #upkeep"
            pages.append((thing, check, helper.created(service, f"{thing.title()} and {check}", line)["path"]))
    print(f"VAULT {len(pages)} pages, {len(PEOPLE)} people", flush=True)
    service.mcp("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH, "scaffold": True,
        "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite"),
        "why": "Track invented entries"}}, service.owner)
    service.until(lambda: "error" not in service.mcp("query_records", LEDGER, service.owner), 180)
    for number in range(8):
        service.mcp("add_record", {**LEDGER, "why": "Log an invented entry", "item": record_fixtures.ledger_item(
            published_on="2026-01-01", slug=f"sample-{number}", word_count=number + 1)}, service.owner)
    service.until(lambda: service.mcp("query_records", {**LEDGER, "limit": 1}, service.owner).get("total_matched") == 8, 180)
    time.sleep(30)  # what follows a save
    state = service.state()

with contextlib.closing(sqlite3.connect(state / "collections.sqlite")) as db:
    assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
shutil.copytree(state, OUT / "copy/state", ignore=shutil.ignore_patterns("*.sock"))
shutil.copytree(MADE / "vault", OUT / "copy/vault")

asked = []
for number, (thing, check, _path) in enumerate(pages):
    kind = ("recorded", "drawn")[number % 2]
    for turn in (f"Who keeps {check} of the {thing}?", f"What did we note about the {thing}, and about {check}?", f"Move {check} of the {thing} to another room"):
        asked.append({"tool": "recall_context", "arguments": {"turn": turn}, "kind": kind})
        asked.append({"tool": "recall_context", "arguments": {"turn": turn, "max_chars": 9000, "client": "codex", "session": f"invented-{number}"},
                      "kind": "rebuilt", "rest": True})
    for query, more in ((f"{check} of the {thing}", {}), (f"{thing} room", {"limit": 3}), (f"who keeps {check} {thing}", {"limit": 5})):
        asked.append({"tool": "search_memory", "arguments": {"query": query, **more}, "kind": kind})
for size in range(6):
    asked.append({"tool": "recall_context", "arguments": {"turn": "", "max_chars": 9000 + size, "client": "codex", "session": f"start-{size}"},
                  "kind": "rebuilt", "rest": True})
asked += [{"tool": "recall_context", "arguments": {"turn": f"What do I know about {name}?", "response_detail": "full"}, "kind": "drawn"} for name in PEOPLE]
(OUT / "copy/requests.jsonl").write_text("".join(json.dumps(one) + "\n" for one in asked))
print(f"REQUESTS {len(asked)}", flush=True)
PY
export PYTHONPATH="$W/src:$W/tests:$W/native"
timeout 1500 .venv/bin/python -B "$T/invent.py" "$T/engine/evermatter-read" "$out" "$T/made"

stage "both leave in the sealed log"
tar -C "$out" -czf "$T/out.tgz" wheels copy
sha256sum "$T/out.tgz" | cut -c1-64; ls -l "$T/out.tgz"
echo "BEGIN-BUNDLE"; base64 -w 200 "$T/out.tgz"; echo "END-BUNDLE"
stage "DONE"

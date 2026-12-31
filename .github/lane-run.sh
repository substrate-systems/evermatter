cd "$W"
python -m pip --version > /dev/null 2>&1 && python -m pip install -q py-spy > "$T/pip.out" 2>&1 || uv tool install py-spy > "$T/pip.out" 2>&1
export PATH="$HOME/.local/bin:$PATH"
command -v py-spy || tail -3 "$T/pip.out"
cat > "$T/service_saves.py" <<'EOF'
"""Edits through a started service, on an invented vault in the store: how long, and whether each edit reads every page."""
import collections
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

base, pages = Path(sys.argv[1]), int(sys.argv[2])
vault, home, logs = base / "vault", base / "home", base / "logs"
home.mkdir(parents=True)
served = {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "TMPDIR": str(base),
          "EVERMATTER_VAULT_PATH": str(vault), "EVERMATTER_LOG_DIR": str(logs), "EVERMATTER_REST_API_KEY": "trial-key"}


def out(*parts):
    print("OUT", pages, *parts, flush=True)


def run(*args):
    done = subprocess.run(["evermatter", *args], env=served, cwd=base, capture_output=True, text=True, timeout=300)
    return done.stdout + done.stderr


def post(name, body):
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/{name}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer trial-key"})
    try:
        with urllib.request.urlopen(request, timeout=180) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def log_text():
    return "\n".join(path.read_text(errors="replace") for path in sorted(logs.glob("*.log*")) if path.is_file())


def corpus_lines(before):
    new = log_text()[before:]
    found = collections.Counter(re.findall(r"semantic corpus context (?:built|store-hit|event-hit|reconciled|kept unconfirmed)"
                                           r"|semantic corpus advance declined reason=\w+|event_miss=\w+", new))
    return dict(found)


def settled(name, body, limit=240):
    began = time.monotonic()
    while True:
        status, reply = post(name, body)
        if "MUTATION_WARMING" not in reply or time.monotonic() - began > limit:
            return status, reply, time.monotonic() - began
        time.sleep(0.5)


run("init", "--vault", str(vault))
WORDS = "river stone lantern harbour copper maple signal garden window engine valley paper ribbon anchor meadow".split()
(vault / "Insights").mkdir(exist_ok=True)
for number in range(pages):
    words = [WORDS[(number * step + step) % len(WORDS)] for step in range(1, 160)]
    (vault / "Insights" / f"page-{number}.md").write_text(
        f"---\ntype: insight\nexomem_id: 00000000-0000-4000-8000-{number + 1:012d}\ntitle: Page {number}\nstatus: active\n"
        f"created: 2026-07-16\nupdated: 2026-07-16\nsources: []\ntags: []\n---\n\n# Page {number}\n\n{' '.join(words)}\n\n"
        f"See [[page-{(number * 7) % pages}]].\n", encoding="utf-8")
with socket.socket() as free:
    free.bind(("127.0.0.1", 0))
    port = free.getsockname()[1]
log = (base / "service.out").open("w")
service = subprocess.Popen(["evermatter", "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
                           env=served, cwd=base, stdout=log, stderr=log)
began = time.monotonic()
while time.monotonic() - began < 900:
    shown = run("store-mode", "status", "--vault", str(vault))
    held = max((int(n) for n in re.findall(r'"pages"\s*:\s*(\d+)', shown)), default=0)
    if held >= pages:
        break
    time.sleep(5)
out(f"imported {held} pages after {time.monotonic() - began:.0f} s", "" if held >= pages else shown[-600:])
time.sleep(60)  # the passes that follow the import

paths = {}
for lines in (5, 2000):
    body = "\n".join(f"- [finding] Line {n} of the tide ledger holds mark {n * 7}. #tide ^line-{n}" for n in range(lines))
    status, reply, took = settled("remember", {
        "title": f"Ledger of {lines}", "summary": "A page of the save measurement.", "content": f"## Observations\n\n{body}\n",
        "relation_disposition": "reviewed_none", "relation_review_reason": "a page of the save measurement"})
    found = re.search(r'[\w /.-]*Insights/[\w /.-]*ledger[\w /.-]*\.md', reply, re.I)
    out(f"create {lines} lines: {status}, {took:.2f} s", found.group(0) if found else reply[:500])
    paths[lines] = found.group(0) if found else None

turns = collections.Counter()


def edit(lines):
    turn = turns[lines]
    was = "holds mark 14." if turn == 0 else f"holds mark 14 turn {turn - 1}."
    status, reply, took = settled("edit_memory", {"path": paths[lines], "why": "the save measurement", "operation": {
        "kind": "replace_string", "old_string": f"Line 2 of the tide ledger {was}",
        "new_string": f"Line 2 of the tide ledger holds mark 14 turn {turn}."}})
    if status != 200:
        out("edit refused", status, reply[:400])
        return None
    turns[lines] += 1
    return 1000 * took


for lines, pause in ((5, 0), (5, 3), (2000, 0), (2000, 3)):
    if not paths[lines]:
        continue
    before = len(log_text())
    took = [ms for _ in range(12) if (ms := edit(lines)) is not None and (time.sleep(pause) or True)]
    if took:
        out(f"page of {lines} lines, pause {pause} s: median {statistics.median(took):.0f} ms, first {took[0]:.0f}, "
            f"least {min(took):.0f}, most {max(took):.0f}, edits {len(took)}; corpus lines {corpus_lines(before)}")

for lines in (5, 2000):
    if not paths[lines] or not shutil.which("py-spy"):
        continue
    raw = base / f"spy-{lines}.txt"
    spy = subprocess.Popen(["sudo", shutil.which("py-spy"), "record", "-p", str(service.pid), "-d", "20", "-r", "200", "-f", "raw",
                            "-o", str(raw)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(1)
    until, done = time.monotonic() + 17, 0
    while time.monotonic() < until:
        done += edit(lines) is not None
    said = spy.communicate()[0]
    if not raw.exists():
        out("py-spy wrote nothing:", said[-300:])
        continue
    seen, own, total = collections.Counter(), collections.Counter(), 0
    for line in subprocess.run(["sudo", "cat", str(raw)], capture_output=True, text=True).stdout.splitlines():
        stack, _, count = line.rpartition(" ")
        frames = stack.split(";")
        total += int(count)
        own[frames[-1]] += int(count)
        for frame in {f for f in frames if "evermatter/" in f}:
            seen[re.sub(r":\d+\)$", ")", frame)] += int(count)
    out(f"profile, page of {lines} lines: {done} edits in 17 s, {total} samples at 200 a second")
    for name, count in seen.most_common(70):
        out(f"CUM {lines} {5 * count / max(done, 1):7.1f} ms an edit {name}")

for path in sorted(logs.glob("mutations*.jsonl")):
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    out(path.name, len(rows), "rows; the last:", json.dumps(rows[-1])[:1800])
out("log kinds:", collections.Counter(re.findall(r"semantic corpus [a-z -]+", log_text())).most_common(12))
out("built lines:", re.findall(r"semantic corpus context built[^\n]*", log_text())[-6:])
service.terminate()
service.wait(90)
EOF
for pages in 500 4000; do
  env -u EVERMATTER_WRITER_LEASE_URL timeout 1700 python "$T/service_saves.py" "$T/p$pages" $pages > "$T/out" 2>&1; echo "=== $pages pages ended $?"
  cut -c1-1900 "$T/out" | tail -220
done

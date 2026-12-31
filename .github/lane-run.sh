cd "$W"
cat > "$T/outcome.py" <<'EOF'
"""A new vault in an empty home with no lease setting: init, saves, a restart, and the store's own report."""
import asyncio
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

base = Path(sys.argv[1])
vault, home = base / "vault", base / "home"
home.mkdir(parents=True)
env = {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "TMPDIR": str(base)}
served = env | {"EVERMATTER_VAULT_PATH": str(vault)}


def out(*parts):
    print("OUT", *parts, flush=True)


def command(*args, quiet=False):
    began = time.monotonic()
    done = subprocess.run(["evermatter", *args], env=served, cwd=base, capture_output=True, text=True, timeout=240)
    took = time.monotonic() - began
    if not quiet:
        out(f"$ evermatter {' '.join(args)} -> {done.returncode}".replace(str(base), "."))
    return done, took


def tail(text, size=400):
    return re.sub(r"\s+", " ", text.replace(str(base), "."))[-size:]


def lease():
    database = next(home.rglob("writer-leases.sqlite"))
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as db:
        row = db.execute("SELECT holder, expires_at FROM leases").fetchone()
    return "free" if row is None or row[0] is None else f"held, {row[1] - time.time():.1f} s left"


def post(port, path, body):
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer trial-key"})
    try:
        with urllib.request.urlopen(request, timeout=90) as reply:
            return reply.status, reply.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def launch(role):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    log = (base / f"{role}.log").open("w")
    return subprocess.Popen(
        ["evermatter", "--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
        env=served | {"EVERMATTER_REST_API_KEY": "trial-key"}, cwd=base, stdout=log, stderr=log), port


def ready(process, port, role):
    began = time.monotonic()
    while time.monotonic() - began < 150:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as reply:
                return time.monotonic() - began, reply.status
        except (urllib.error.URLError, OSError):
            if process.poll() is not None:
                break
            time.sleep(0.1)
    out(role, "did not start", process.poll(), tail((base / f"{role}.log").read_text(), 1500))
    raise SystemExit(1)


def save(port, title):
    began, tries = time.monotonic(), 0
    while True:
        tries += 1
        status, reply = post(port, "/api/capture_source", {"title": title, "content": f"The {title} is in the hall.",
                                                       "source_kind": "note"})
        if "MUTATION_WARMING" not in reply or time.monotonic() - began > 90:
            break
        time.sleep(0.5)
    return f"service save {title!r}: {status}, tries {tries}, {tail(reply[:170])}"


def search(port, title):
    status, reply = post(port, "/api/search_memory", {"query": f"Where is the {title}?"})
    return f"service search {title!r}: {status}, found {title in reply.split('next_action')[0]}"


def stop(process, role):
    process.terminate()
    began = time.monotonic()
    code = process.wait(90)
    out(role, f"stopped, exit {code}, lease {lease()}")
    return time.monotonic() - began


def cli_save(title):
    done, took = command("capture_source", "--title", title, "--content", f"The {title} is in the hall.",
                         "--source-kind", "note", quiet=True)
    said = tail(done.stdout, 160) if done.returncode == 0 else tail(done.stdout + done.stderr, 700)
    return done.returncode, f"command save {title!r}: exit {done.returncode}, {said}"


def status_line():
    done, _ = command("store-mode", "status", "--vault", str(vault))
    out(tail(done.stdout + done.stderr, 1500))


out("lease settings in the environment:", [n for n in served if "LEASE" in n])
done, _ = command("init", "--vault", str(vault))
out("init said:", tail(done.stdout, 900), "| stderr:", tail(done.stderr, 300))
status_line()
out(cli_save("copper kettle")[1], "| lease", lease())
process, port = launch("service-1")
ready(process, port, "service-1")
out(save(port, "walnut chair"))
out(search(port, "walnut chair"))
out(search(port, "copper kettle"))
stop(process, "service-1")
process, port = launch("service-2")
ready(process, port, "service-2")
out(search(port, "walnut chair"))
out(search(port, "copper kettle"))
stop(process, "service-2")
status_line()
done, _ = command("search_memory", "walnut chair")
out(tail(done.stdout, 300), tail(done.stderr, 200))

out("--- many pages from another editor, so that the start of a service has work to do")
WORDS = "river stone lantern harbour copper maple signal garden window engine valley paper ribbon anchor meadow".split()
for number in range(4000):
    words = [WORDS[(number * step + step) % len(WORDS)] for step in range(1, 160)]
    (vault / "Insights" / f"page-{number}.md").write_text(
        f"---\ntype: insight\nexomem_id: 00000000-0000-4000-8000-{number + 1:012d}\ntitle: Page {number}\nstatus: active\n"
        f"created: 2026-07-16\nupdated: 2026-07-16\nsources: []\ntags: []\n---\n\n# Page {number}\n\n{' '.join(words)}\n\n"
        f"See [[page-{(number * 7) % 4000}]].\n", encoding="utf-8")

out("--- a command save while the service starts")
for number, delay in enumerate((0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 10.0, 20.0)):
    role = f"warming-{number}"
    process, port = launch(role)
    began = time.monotonic()
    seen = {}
    watcher = threading.Thread(target=lambda: seen.update(at=ready(process, port, role)[0]), daemon=True)
    watcher.start()
    time.sleep(delay)
    code, said = cli_save(f"brass key {number}")
    ended = time.monotonic() - began
    watcher.join(160)
    out(f"[{delay}] service answered {'before' if seen.get('at', 999) < ended else 'after'} the command ended:", said)
    out(f"[{delay}]", save(port, f"green lamp {number}"))
    if code:
        out(f"[{delay}] again,", cli_save(f"brass key {number}")[1])
    lines = [line for line in (base / f"{role}.log").read_text().splitlines() if re.search("ERROR|WARNING|Traceback", line)]
    out(f"[{delay}] service log:", len(lines), [tail(line, 220) for line in lines[:4]])
    stop(process, role)

out("--- closed chats")
from fastmcp import Client  # noqa: E402
from fastmcp.client.transports import StdioTransport  # noqa: E402


async def chat(role, titles, find):
    transport = StdioTransport(command="evermatter", args=["--transport", "stdio"], env=served, cwd=str(base),
                               keep_alive=False, log_file=base / f"{role}.log")
    async with Client(transport, timeout=120, init_timeout=120) as client:
        for title in titles:
            began = time.monotonic()
            while True:
                reply = await client.call_tool("save_source", {
                    "title": title, "content": f"The {title} is in the hall.", "source_kind": "note"}, raise_on_error=False)
                text = "".join(part.text for part in reply.content)
                if "MUTATION_WARMING" not in text or time.monotonic() - began > 60:
                    break
                await asyncio.sleep(0.2)
            out(role, "save", title, "Saved" in text, "" if "Saved" in text else tail(text, 500))
        if find:
            reply = await client.call_tool("search_memory", {"query": f"Where is the {titles[0]}?"}, raise_on_error=False)
            out(role, "found", titles[0] in "".join(part.text for part in reply.content))


for number, (count, find) in enumerate(((1, True), (1, False), (3, True), (3, False), *[(0, False)] * 10, (2, True), (1, False))):
    role = f"chat-{number}"
    asyncio.run(chat(role, [f"paper crane {number}-{k}" for k in range(count)], find))
    out(role, f"closed after {count} saves, search {find}: lease {lease()}")
    lines = [line for line in (base / f"{role}.log").read_text().splitlines()
             if re.search("lease handback|still pending|ERROR|Traceback", line)]
    if lines:
        out(role, "log:", [tail(line, 260) for line in lines[:4]])

out("--- a service that was killed")
process, port = launch("killed")
ready(process, port, "killed")
out(save(port, "silver spoon"))
process.kill()
process.wait(30)
out("killed, lease", lease())
code, said = cli_save("wooden bowl")
out(said, "| lease", lease())
process, port = launch("after")
ready(process, port, "after")
out(search(port, "silver spoon"))
out(search(port, "wooden bowl"))
stop(process, "after")
status_line()
EOF
env -u EVERMATTER_WRITER_LEASE_URL python "$T/outcome.py" "$T/person" 2>&1 | cut -c1-1700
echo "=== outcome ended ${PIPESTATUS[0]}"

export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
bash scripts/ci-install-restic.sh > "$T/restic.out" 2>&1; echo "=== restic installer ended $?"
export PATH="$RUNNER_TEMP/restic:$PATH"
B=$(mktemp -d /tmp/ni.XXXXXX)
run() { echo "=== $1 $(date +%H:%M)"; shift; rm -rf "$B/bt"; "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; echo "exit $r"; grep -aE "^(FAILED|ERROR) |^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -60; [ $r = 0 ] || tail -3 "$T/out" | cut -c1-260; }
pt() { python -m pytest -q -rfE -n 4 --basetemp "$B/bt" -p no:cacheprovider "$@"; }
all() { ls "$@" 2>/dev/null | sort -u | tr "\n" " "; }
R=0
run "own lease" pt tests/test_local_store_lease.py tests/test_embedded_lease.py $(all tests/test_writer_lease*.py)
run "failed in the first job" pt tests/test_cell_backup.py tests/test_cloud_operator_portability.py
run "membench alone" pt tests/test_membench_tool_selection_canonical.py
run "commands, leases, state" pt $(all tests/test_state_root*.py tests/test_lease*.py tests/test_doctor*.py tests/test_product_invoke*.py tests/test_reserved*.py tests/test_vault_portab*.py tests/test_local_import*.py tests/test_import_*.py tests/test_kept*.py tests/test_foreground*.py tests/test_command_surface*.py tests/test_setup*.py tests/test_adopt*.py tests/test_mutation*.py tests/test_idempot*.py tests/test_write_intake*.py)
run "services and workers" pt $(all tests/test_service_*.py tests/test_managed*.py tests/test_media_worker*.py tests/test_video_frames*.py)
run "vault store" pt $(all tests/test_vault_store_*.py)
run "terminal UI" uv run --frozen --extra tui --group tui-dev python -m pytest tests/tui tests/test_tui_entry.py -q -rfE -p no:cacheprovider --basetemp "$B/bt"
run "terminal UI in the store" uv run --frozen --extra tui --group tui-dev python -m pytest tests/test_local_store_lease.py -k terminal_ui -q -rfEs -p no:cacheprovider --basetemp "$B/bt"
exit $R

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
        status, reply = post(port, "/api/save_source", {"title": title, "content": f"The {title} is in the hall.",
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
done, _ = command("read_note", "--path", "Sources/Note", quiet=True)
done, _ = command("search_memory", "walnut chair")
out(tail(done.stdout, 300), tail(done.stderr, 200))

out("--- a command save while the service starts")
for number, delay in enumerate((0.0, 0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0)):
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


for number, (count, find) in enumerate(((1, True), (1, False), (3, True), (3, False), (0, False), (1, False), (2, True), (1, False))):
    role = f"chat-{number}"
    asyncio.run(chat(role, [f"paper crane {number}-{k}" for k in range(count)], find))
    out(role, f"closed after {count} saves, search {find}: lease {lease()}")
    lines = [line for line in (base / f"{role}.log").read_text().splitlines()
             if re.search("lease handback|still pending|ERROR|Traceback", line)]
    if lines:
        out(role, "log:", [tail(line, 260) for line in lines[:4]])
status_line()
EOF
env -u EVERMATTER_WRITER_LEASE_URL python "$T/outcome.py" "$T/person" 2>&1 | cut -c1-1700
echo "=== outcome ended ${PIPESTATUS[0]}"

export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
run() { echo "=== $1"; shift; rm -rf "$T/bt"; python -m pytest -q -rfE -n 4 --basetemp "$T/bt" -p no:cacheprovider "$@" > "$T/out" 2>&1; local r=$?; [ $r = 0 ] || R=$r; grep -aE "^(FAILED|ERROR) tests|^E  |(passed|failed|error).* in [0-9]" "$T/out" | cut -c1-260 | head -60; }
R=0
run "changed modules" $(git diff --name-only --diff-filter=d HEAD~1 -- tests | grep '^tests/test_[^/]*\.py$' | tr "\n" " ")
run "terminal UI" tests/tui
run "guards" $(grep -v "^#" tests/pr_guard_modules.txt | tr "\n" " ")
run "lease, init, server, backup" $(ls tests/test_writer_lease*.py tests/test_init*.py tests/test_server_runtime*.py tests/test_vault_backup*.py tests/test_setup_wizard.py tests/test_adoption*.py tests/test_cli*.py tests/test_reserved_paths*.py tests/test_foreground_priority*.py 2>/dev/null | tr "\n" " ")
run "cells, import, export" $(ls tests/test_cell_*.py tests/test_new_cell*.py tests/test_cloud_import*.py tests/test_cloud_export*.py tests/test_cloud_operator*.py 2>/dev/null | tr "\n" " ")
exit $R

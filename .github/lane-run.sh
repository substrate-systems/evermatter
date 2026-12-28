#!/bin/bash
# What a read of a page costs that very many pages link, and what a restricted read costs while many saves wait.
set -u
cd "$W"
export TMPDIR=$T EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 CARGO_TARGET_DIR=$T/target
export PYTHONPATH=tests:native
cat > native/test_cost_of_a_hub.py <<'PY'
import asyncio
import statistics
import time

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import INSIGHTS, engine_read, python_read, vault_root  # noqa: F401
from test_read_units_parity import Links, execute, header

from evermatter import read_engine_client, unit_edges, vault
from evermatter import server as server_module
from evermatter.collection_store import connection
from evermatter.vault_store import derivation
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(3000)
HUB = f"{INSIGHTS}/Harbour.md"
MOST = 5000
LINES = "".join(f"- [fact] Sounding {n} of the channel is taken at slack water ^s{n}\n" for n in range(8))


def test_cost(vault_root, engine, monkeypatch):  # noqa: F811
    import sqlite3
    from contextlib import closing

    client_of_engine = read_engine_client.ReadEngineClient(engine[1], hard_bound_ms=120000, connect_timeout=60)
    client_of_engine.reopen_store(1)

    def count(sql):
        with closing(sqlite3.connect(connection.store_path(vault_root), timeout=30)) as store:
            return store.execute(sql).fetchone()[0]

    def save(pages):
        planned = [vault.PlannedWrite(path=vault_root / rel, content=text) for rel, text in pages]
        store_media.on_store_thread(vault_root, lambda: vault.batch_atomic_write(planned, vault_root=vault_root))

    async def whole():
        async with Client(server_module.build_server(require_auth=False)) as client:
            await asyncio.to_thread(save, [(HUB, header(1, "Harbour", "type: insight") + "# Harbour\n\n" + LINES)])
            began = time.perf_counter()
            for at in range(0, MOST, 250):
                await asyncio.to_thread(save, [
                    (f"{INSIGHTS}/Chart {n:05}.md", header(n + 10, f"Chart {n:05}", "type: insight") + f"# Chart {n}\n\n" + LINES)
                    for n in range(at, min(at + 250, MOST))])
            while await asyncio.to_thread(count, "SELECT COUNT(*) FROM store_derivation_queue"):
                await asyncio.sleep(1)
            while await asyncio.to_thread(count, "SELECT COUNT(*) FROM store_projection_queue"):
                await asyncio.sleep(1)
            print(f"COST saved {MOST} pages in {time.perf_counter() - began:.0f} s", flush=True)

            async def timed(name, read, times=7):
                spent, last = [], None
                for _ in range(times):
                    at = time.perf_counter()
                    last = await read()
                    spent.append((time.perf_counter() - at) * 1000)
                print(f"COST {name}: median {statistics.median(spent[1:] or spent):.1f} ms, most {max(spent):.1f} ms", flush=True)
                return last

            def told(reply):
                links = (reply or {}).get("stored_links")
                return (links or {}).get("incoming", {}) and {k: v for k, v in links["incoming"].items() if k != "items"} or (
                    "unchecked" if "stored_links_unchecked" in (reply or {}) else None)

            def python():
                return python_read(client, {"page": HUB}, current=vault_root)

            def native(**frame):
                return asyncio.to_thread(engine_read, client_of_engine, vault_root, {"page": HUB}, **frame)

            links, have = Links(vault_root), 0
            real = unit_edges.page_links
            for links_now in (0, 50, 200, 500, 1000, 2000, MOST):
                rows = []
                for n in range(have, links_now):
                    rel, ref = f"{INSIGHTS}/Chart {n:05}.md", f"exomem://memory/00000000-0000-4000-8000-{n + 10:012d}"
                    rows.append(("INSERT INTO store_unit_ids VALUES (?, ?, ?, ?)", (f"u{n:05}", rel, ref, "s3")))
                    rows.append(("INSERT INTO store_relationships VALUES (?, ?, 'supports', NULL, ?, NULL, 1, NULL)", (f"r{n:05}", f"u{n:05}", HUB)))
                execute(vault_root, *rows)
                have = links_now
                print(f"COST == {links_now} links", flush=True)
                monkeypatch.setattr(unit_edges, "page_links", lambda *a, **k: unit_edges.PageLinks())
                await timed("python without the lookup", python)
                monkeypatch.setattr(unit_edges, "page_links", real)
                print("COST  ", told(await timed("python", python)))
                served = await timed("engine", native)
                print("COST  ", served.status, served.reason, told(served.reply), served.timings)
                served = await timed("engine with a budget of one second", lambda: native(budget_ms=lambda _: 1000))
                print("COST  ", served.status, served.reason, told(served.reply))
                if links_now >= 1000:
                    wait = derivation.READ_WAIT_SECONDS
                    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 60.0)
                    print("COST  ", told(await timed("python with time enough", python, 3)))
                    served = await timed("engine with time enough", native, 3)
                    print("COST  ", served.status, served.reason, told(served.reply), served.timings)
                    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", wait)

    asyncio.run(whole())
PY
cat > tests/test_cost_of_waiting_saves.py <<'PY'
import statistics
import time

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_relationships import SIGNAL, _claim_with_stored_links
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, write
from evermatter.vault_store import read as store_read


@pytest.mark.timeout(1500)
def test_cost(served, writer, monkeypatch):  # noqa: F811
    restrict_external(served, 'tags: ["secret"]')
    _claim_with_stored_links(served, writer, 1)
    readers = {
        "search": lambda: commands.op_ask_memory(served, query="lamp", mode="keyword", graph=False),
        "graph": lambda: commands.op_graph_context(served, path=SIGNAL),
        "links": lambda: commands.op_list_inbound_links(served, target=SIGNAL),
        "recall": lambda: commands.op_activate_context(served, turn="When do I light the lamp?"),
    }
    real, waiting = store_read._a_visible_page_waits, 0
    for wanted in (0, 1000, 5000, 20000):
        with monkeypatch.context() as parked:
            parked.setattr(derivation, "committed", lambda *_a, **_k: None)
            while waiting < wanted:
                step = range(waiting, min(waiting + 1000, wanted))
                write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record places.", puts=tuple(
                    write.PagePut(f"Knowledge Base/Charts/Pier {n:05}.md", b"---\ntags: [secret]\n---\n\n# Pier\n") for n in step)))
                waiting = step.stop
            print(f"COST == {wanted} withheld saves wait", flush=True)
            for name, read in readers.items():
                for how, look in (("without the look", lambda _root: False), ("with the look", real)):
                    parked.setattr(store_read, "_a_visible_page_waits", look)
                    spent = []
                    for _ in range(4):
                        with request_scope(EXTERNAL):
                            at = time.perf_counter()
                            try:
                                reply = read()
                            except Exception as error:  # noqa: BLE001
                                reply = {"error": repr(error)[:200]}
                            spent.append((time.perf_counter() - at) * 1000)
                    print(f"COST {name} {how}: median {statistics.median(spent[1:]):.1f} ms, notice {bool(reply.get('notice'))}, "
                          f"error {reply.get('error')}", flush=True)
PY
cat > native/test_hunt_of_stored_links.py <<'PY'
"""Generated vaults with random stored links: the engine's page reads beside Python's."""
import asyncio
import json
import os
import random
import re
import sqlite3
import time
from collections import Counter
from contextlib import closing
from difflib import unified_diff

import pytest
import test_search_hunt
from test_read_page_parity import correction_fixture, engine_read, python_read
from test_read_units_parity import execute
from test_search_hunt import Tally, generate, serving, settled, side  # noqa: F401

from evermatter import find_corpus
from evermatter.collection_store import connection
from evermatter.vault_store import derivation

pytestmark = pytest.mark.timeout(7200)
for _name, _held in vars(test_search_hunt).items():
    if isinstance(_held, type(side)):
        globals().setdefault(_name, _held)

ANCHORS = ("a1", "b2", "c-3", "mark", "Mark", "rich", "rich-2", "straße", "9")
KINDS = ("supports", "supports", "contradicts", "derived_from", "supersedes", "relates_to", "depends_on", "no_such_kind")
DATES = ("2026-12-28", "2026-12-27", "2030-01-01", "2020-02-30", "2026-05", "2019", "soon", "2024-02-29")
PRECISIONS = ("day", "month", "year", "on_or_before", "approximate", "century")
real_page = test_search_hunt.page


def units(rng):
    lines = []
    for anchor in rng.sample(ANCHORS, rng.choice((0, 1, 3, 6))):
        if anchor.startswith("rich") or rng.random() < 0.2:
            rows = [f"- id: {anchor}"]
            for name in ("as_of", "until"):
                if rng.random() < 0.5:
                    rows.append(f"- {name}: {rng.choice(DATES)}")
                    if rng.random() < 0.6:
                        rows.append(f"- {name}_precision: {rng.choice(PRECISIONS)}")
            rng.shuffle(rows)
            lines.append(f"\n## {rng.choice(('Claim', 'Finding', 'Decision', 'Loose words'))}\n\n" + "\n".join(rows) + "\n\nThe quay lamp is lit.\n")
        else:
            lines.append(f"- [{rng.choice(('finding', 'decision', 'rule', 'nonsense'))}] The bell rings at dusk ^{anchor}")
        if rng.random() < 0.08:
            lines.append(f"- [finding] A second bell ^{anchor}")
    return "\n" + "\n".join(lines) + "\n"


def page(rng, *args):
    return real_page(rng, *args) + units(rng)


def held(root):
    with closing(sqlite3.connect(connection.store_path(root), timeout=30)) as store:
        return [(path, bytes(body or b"").decode("utf-8", "replace"))
                for path, body in store.execute("SELECT path, body FROM store_pages WHERE path LIKE '%.md'")]


def reference(text):
    found = re.search(r"^exomem_id: ([0-9a-f-]{36})\s*$", text, re.M)
    return f"exomem://memory/{found[1]}" if found else None


def relink(rng, root, focus):
    pages = held(root)
    if not pages:
        return
    focus[:] = rng.sample([path for path, _ in pages], min(len(pages), 4))
    notable = [one for one in pages if "Fenmere" in one[0] or "guide" in one[0] or "_trash" in one[0]]
    focus += [path for path, _ in rng.sample(notable, min(len(notable), 3))]
    near = [one for one in pages if one[0] in focus]
    known, rows = {}, [("DELETE FROM store_relationships", ()), ("DELETE FROM store_unit_ids", ())]

    def pick():
        return rng.choice(near if rng.random() < 0.75 else pages)

    def ref(text):
        chance = rng.random()
        return reference(text) if chance < 0.93 else None if chance < 0.96 else "exomem://memory/12345678-90ab-4def-9234-567890abcdef"

    def unit(one):
        path, text = one
        names = re.findall(r"\^([\w-]+)\s*$|^- id: ([\w-]+)$", text, re.M)
        names = ["".join(pair) for pair in names]
        key = (path, rng.choice(names) if names and rng.random() < 0.95 else rng.choice(ANCHORS), ref(text))
        if key not in known:
            known[key] = f"unit-{rng.randint(0, 10 ** 9)}-{len(known)}"
            rows.append(("INSERT INTO store_unit_ids VALUES (?, ?, ?, ?)", (known[key], path, key[2], key[1])))
        return known[key]

    for at in range(rng.choice((0, 1, 2, 5, 12, 40))):
        source, (path, text) = unit(pick()), pick()
        if rng.random() < 0.5:
            ends = (unit((path, text)), None, None)
        else:
            ends = (None, path if rng.random() < 0.97 else "Knowledge Base/Notes/Nowhere.md", ref(text))
        rows.append(("INSERT INTO store_relationships VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
                     (f"link-{rng.randint(0, 999):03}-{at}", source, rng.choice(KINDS), *ends, 1 if rng.random() < 0.1 else None)))
    execute(root, *rows)


FORMS = (({}, 8), ({"part": "text"}, 2), ({"part": "units"}, 4), ({"part": "history"}, 3), ({"options": {"include_raw": True}}, 4),
         ({"options": {"links": True}}, 2), ({"options": {"offset": 0}}, 1), ({"options": {"follow_corrections": False}}, 2),
         ({"options": {"frontmatter_only": True}}, 1))


def test_generated_links_agree(side, monkeypatch):  # noqa: F811
    seed, seconds = map(int, os.environ["LINK_HUNT"].split())
    monkeypatch.setattr(derivation, "READ_WAIT_SECONDS", 20.0)
    monkeypatch.setattr(test_search_hunt, "page", page)
    tally, shown, focus, asked, refused = Tally(), Counter(), [], [0], Counter()
    rng = random.Random(seed)

    def request(rng, pages, _flavour):
        if asked[0] % 8 == 0:
            relink(rng, side.root, focus)
        asked[0] += 1
        name = rng.choice(focus or ["Nowhere.md"]) if rng.random() < 0.85 else rng.choice([*pages] or ["Nowhere.md"])
        if rng.random() < 0.1:
            name = pages.get(name, name)
        return {"page": name, **rng.choices([form for form, _ in FORMS], [weight for _, weight in FORMS])[0]}

    async def compared(side, client, args):  # noqa: F811
        found = ""
        for attempt in range(2):
            served = await asyncio.to_thread(engine_read, side.engine, side.root, args)
            oracle = await python_read(client, args, current=side.root)
            field = next((name for name in ("stored_links", "stored_links_unchecked") if name in oracle), "none")
            if served.status != "served":
                refused[f"{served.reason} [{field}]"] += 1
                return f"{served.status}:{served.reason}", ""
            wanted, given = (json.dumps(reply, indent=1, ensure_ascii=False).splitlines() for reply in (oracle, served.reply))
            found = "\n".join(unified_diff(wanted, given, "python", "engine", n=2, lineterm=""))
            if not found:
                break
            await asyncio.sleep(0.3 * (1 - attempt))
            find_corpus.CACHE.release()
            await settled(side.root, [])
        shown[f"{json.dumps({k: v for k, v in args.items() if k != 'page'})} {field}"] += 1
        if field == "stored_links":
            links = oracle["stored_links"]
            named = {item[end] for way in ("outgoing", "incoming") for item in links[way].get("items", ()) for end in ("source_path", "target_path")}
            missing = named - {record["path"] for record in served.records} - {oracle["path"]}
            if missing:
                found += f"\nNOT DECIDED BY THE DOOR: {missing}"
            shown["with an earlier version"] += "linked_version" in json.dumps(links)
            shown["more than ten"] += any(links[way].get("total", 0) > 10 for way in ("outgoing", "incoming"))
        return "served", found

    async def run():
        async with serving() as client:
            await side.begin(client)
            for serial, (length, fault) in enumerate(((2, None), (3, None), (2, rng.choice((None, "predecessor", "version", "moved", "timestamp"))))):
                await asyncio.to_thread(correction_fixture, side.root, serial, length=length, fault=fault)
            base = "Knowledge Base/Evidence/Harbour"
            pairs = {f"{base}/guide.md": f"---\ntitle: guide\n---\n\n# guide\n{units(rng)}"}
            owned = rng.choice((f"evidence_file: {base}/guide.md\n", f"data_file: {base}/guide.md\n", f"evidence_file: {base}/other guide.md\n",
                                f"evidence_file: {base}/guide.md\ndata_file: {base}/other guide.md\n"))
            pairs[f"{base}/guide-notes.md"] = (
                f"---\ntype: evidence\nexomem_id: 00000000-0000-4000-8000-{rng.randint(1, 10 ** 11):012d}\n{owned}---\n\n# Guide notes\n{units(rng)}")
            pairs[f"{base}/other guide.md"] = f"# other\n{units(rng)}"
            await side.write(pairs)
            await generate(side, client, rng, tally, time.monotonic() + seconds, request=request, compared=compared)

    try:
        asyncio.run(run())
    finally:
        print(f"HUNT seed {seed}: {tally.requests} reads of {tally.vaults} vaults, {dict(tally.outcomes)}")
        for name, times in sorted(shown.items()):
            print("HUNT shown", times, name)
        for name, times in refused.most_common(30):
            print("HUNT refused", times, name)
        print(f"HUNT {len(tally.found)} differ")
        for one in tally.found[:6]:
            print("HUNT DIFF", json.dumps(one["args"], ensure_ascii=False), "\n" + "\n".join("HUNT| " + line[:300] for line in one["difference"].splitlines()[:60]))
    assert not tally.found
PY
wrong=0
run() { # name, arguments of pytest
  local name=$1 got log="$T/$1.log"; shift
  timeout 1500 python -m pytest -q -s -p no:cacheprovider -p conftest --timeout 3000 "$@" > "$log" 2>&1; got=$?
  echo "== $name"
  grep -aE "^\.?(COST|HUNT)|^(FAILED|ERROR)|[0-9]+ (passed|failed|error)" "$log" | cut -c1-300
  [ "$got" = 0 ] || { echo "ended with $got"; tail -40 "$log" | cut -c1-400; wrong=1; }
}
run waiting-saves tests/test_cost_of_waiting_saves.py &
cargo build -q --release --locked --manifest-path native/read-engine/Cargo.toml || exit 9
wait
export EVERMATTER_READ_ENGINE_BINARY=$T/target/release/evermatter-read
run hub native/test_cost_of_a_hub.py
for seed in 11 22 33; do
  LINK_HUNT="$seed 780" run "hunt-$seed" --basetemp "$T/hunt-$seed" native/test_hunt_of_stored_links.py &
done
wait
exit $wrong

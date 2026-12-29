"""Two checks on a published release, in a throwaway vault of invented pages: what a review decision costs the saves
beside it when no review pass is held, and what is left of a save whose service dies before the answer."""
import asyncio, json, os, re, signal, sys, time
from pathlib import Path
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
T = Path(os.environ["T"])
SKIP = ("store", "save_notice", "reporting_detail")

def data_of(result):
    d = result.structured_content or {}
    if not d and result.content:
        try: d = json.loads(result.content[0].text)
        except Exception: d = {"text": result.content[0].text}
    return d
def code(d): return (d.get("error") or {}).get("code")
def ref_in(d):
    m = re.search(r"evermatter://queued-write/[0-9a-f]{32}", json.dumps(d)); return m and m.group(0)
def client(n):
    return Client(StdioTransport(sys.executable, ["-I", "-m", "evermatter", "--transport", "stdio"], env=dict(os.environ), cwd=str(T / "work"),
                                 log_file=open(T / f"server{n}.log", "a")), timeout=120, init_timeout=120)
async def call(c, tool, **a):
    return data_of(await c.call_tool(tool, a, raise_on_error=False))
async def note(c, title, line):
    return await call(c, "create_note", title=title, type="insight", content=f"{title} text.\n\n## Observations\n- [finding] {line}", unlinked_reason="test page")
async def ready(c, title):
    for _ in range(150):
        d = await note(c, title, "It is a first line.")
        if code(d) != "MUTATION_WARMING": return d
        await asyncio.sleep(2)
def server_pids():
    me, out = os.getpid(), []
    for p in Path("/proc").glob("[0-9]*"):
        try:
            if int(p.name) != me and str(T) in (p / "environ").read_bytes().decode(errors="replace") and b"--transport" in (p / "cmdline").read_bytes(): out.append(int(p.name))
        except OSError: pass
    return out

async def decisions():
    items = []
    async with client("a") as c:
        for t in await c.list_tools():
            if t.name in ("decide_review_item", "list_review_items"): print("schema", t.name, json.dumps(t.inputSchema)[:900])
        print("first save", code(await ready(c, "Kettle repair")) or "saved")
        for _ in range(40):
            d = await call(c, "list_review_items", limit=20); items = [i for i in (d.get("items") or []) if i.get("ref") or i.get("id")]
            if items: break
            await asyncio.sleep(5)
        print("review items", len(items), json.dumps(items[:1])[:600], "" if items else json.dumps(d)[:900])
    if not items: return print("?     decision: the vault gives no review item")
    async with client("b") as c:
        print("saves after a new start:", code(await ready(c, "Lamp repair")) or "saved")
        took, stop = [], asyncio.Event()
        async def saves():
            n = 0
            while not stop.is_set():
                n += 1; at = time.monotonic(); d = await note(c, f"Side note {n}", f"Side line number {n}.")
                took.append((round(time.monotonic() - at, 1), "queued" if d.get("queued_write") or ref_in(d) and not code(d) else code(d) or "saved")); await asyncio.sleep(0.3)
        beside = asyncio.create_task(saves()); await asyncio.sleep(1); start = time.monotonic(); tries = []
        for item in (items[0], items[0], items[-1]):
            for _ in range(12):
                at = time.monotonic()
                try: d = await asyncio.wait_for(call(c, "decide_review_item", decision="dismiss", review_item=item.get("ref") or item.get("id"), why="It is an invented test page."), 400)
                except Exception as e: d = {"error": {"code": type(e).__name__}}
                tries.append((round(time.monotonic() - at, 1), code(d) or "decided", str(d.get("user_summary") or d.get("error"))[:140]))
                if code(d) not in ("REVIEW_QUEUES_WARMING", "COLLECTION_STORE_BUSY"): break
                await asyncio.sleep(5)
        stop.set(); await beside
        print("decision tries:"); [print("   ", t) for t in tries]
        slow = sorted(took, reverse=True)
        bad = [t for t in took if t[1] not in ("saved", "queued")]
        print(f"{'OK' if tries[0][1] == 'decided' and not bad and slow[0][0] < 10 else 'FAULT'}    decision: first {tries[0][:2]}, total {time.monotonic() - start:.0f} s; {len(took)} saves beside it, slowest {slow[:3]}, refused {len(bad)} {bad[:3]}")

async def held():
    """The store stays locked past the answer time of a save: what does the caller get, and what becomes of the save?"""
    import sqlite3
    stores = []
    for p in (T / "ev", T / "state", T / "vault"):
        for f in p.rglob("*"):
            try:
                if f.is_file() and f.open("rb").read(15) == b"SQLite format 3":
                    con = sqlite3.connect(f"file:{f}?mode=ro", uri=True)
                    if con.execute("SELECT 1 FROM sqlite_master WHERE name='store_pages'").fetchone(): stores.append(f)
                    con.close()
            except Exception: pass
    print("stores", [str(f).replace(str(T), "") for f in stores])
    async with client("h") as c:
        print("start", code(await ready(c, "Pump repair")) or "saved")
        await call(c, "add_record", collection="Tool loans", new_collection={"natural_key": ["tool"]}, item={"tool": "saw", "place": "shed"}, why="first")
        d = await call(c, "edit_record", collection="Tool loans", record="saw", changes={"place": "attic"}, why="named by its key")
        q = json.dumps((await call(c, "query_records", collection="Tool loans")).get("rows"))
        print("row named by its key:", code(d) or "accepted", "queued" if d.get("queued_write") else "answered at once", "| changed", "attic" in q)
        async def timed(name, coro, limit=60):
            at = time.monotonic()
            try: d = await asyncio.wait_for(coro, limit)
            except Exception as e: d = {"error": {"code": "NO ANSWER " + type(e).__name__}}
            print(f"      {time.strftime('%H:%M:%S')} {name}: {time.monotonic() - at:.1f} s, {code(d) or 'answered'}, reference {'given' if ref_in(d) else 'none'}; {str(d.get('user_summary') or (d.get('error') or {}).get('message'))[:200]}", flush=True)
            return d
        for hold in (6, 8, 9, 12):
            line = f"The pump hums for {hold} seconds."
            con = sqlite3.connect(stores[0], timeout=30, isolation_level=None); con.execute("BEGIN IMMEDIATE")
            print(f"   hold {hold} s from {time.strftime('%H:%M:%S')}")
            async def let_go():
                await asyncio.sleep(hold); con.execute("ROLLBACK"); con.close(); print(f"      {time.strftime('%H:%M:%S')} store free again", flush=True)
            free = asyncio.create_task(let_go())
            save = asyncio.create_task(timed("save", call(c, "add_observation", note="Pump repair", category="finding", text=line))); await asyncio.sleep(3)
            read = asyncio.create_task(timed("record read beside it", call(c, "query_records", collection="Tool loans")))
            look = asyncio.create_task(timed("page read beside it", call(c, "read_page", page="Pump repair")))
            await free
            for wait in (3, 20):
                await asyncio.sleep(wait)
                if save.done() and read.done(): break
                for pid in server_pids():
                    import subprocess
                    print(f"   == stacks {wait} s later, pid {pid}, {time.strftime('%H:%M:%S')}", flush=True)
                    r = subprocess.run(["sudo", "-n", os.environ["PYSPY"], "dump", "--pid", str(pid)], capture_output=True, text=True)
                    print((r.stdout or r.stderr)[:26000], flush=True)
            d, r, p = await asyncio.gather(save, read, look); ref = ref_in(d)
            print("   RAW reply of the save:", json.dumps(d)[:2500])
            state = await timed("state of the save", call(c, "inspect_memory", operation="review.queued_write", arguments={"ref": ref})) if ref else {}
            page = json.dumps(await timed("page read after", call(c, "read_page", page="Pump repair")))
            listed = line in json.dumps((await timed("list of failed saves", call(c, "inspect_memory", operation="review.queued_write"))).get("items") or [])
            print("   RAW list:", json.dumps((await call(c, "inspect_memory", operation="review.queued_write")).get("items"))[:2500])
            next_save = await timed("next save", note(c, f"Pump day {hold}", "It is a later line."))
            landed = line in page
            ok = landed and (ref or not code(d)) or bool(code(d) and (ref or listed))
            print(f"{'OK' if ok else 'FAULT'}    held {hold} s: {code(d) or 'no error'}, reference {'given' if ref else 'none'}; landed {landed}, listed {listed}; next save {code(next_save) or 'saved'}", flush=True)
    log = (T / "serverh.log").read_text(errors="replace").splitlines()
    keep = [l for l in log if re.search(r"WARN|ERROR|held|locked|busy|Traceback|sqlite", l, re.I)]
    print("service log:", len(log), "lines"); [print("  |", l[:400]) for l in log[-60:]]

async def main():
    for f in (held,):
        try: await asyncio.wait_for(f(), 1000)
        except BaseException as e: print("?    ", f.__name__, type(e).__name__, str(e)[:300])
asyncio.run(main())

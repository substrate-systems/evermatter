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

async def killed():
    out = []
    for n, delay in enumerate((0.02, 0.08, 0.15, 0.3, 0.6, 1.2)):
        title, line = f"Kiln check {n}", f"The kiln cools in {n + 3} hours."
        c = client(f"k{n}"); await c.__aenter__(); await ready(c, f"Kiln day {n}")
        before = set(server_pids()); task = asyncio.create_task(note(c, title, line)); await asyncio.sleep(delay); answered = task.done()
        for p in before:
            try: os.kill(p, signal.SIGKILL)
            except OSError: pass
        task.cancel()
        try: await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)
        except Exception: pass
        try: await asyncio.wait_for(c.__aexit__(None, None, None), 15)
        except BaseException: pass
        async with client(f"r{n}") as later:
            await ready(later, f"Kiln evening {n}"); await asyncio.sleep(6)
            page = json.dumps(await call(later, "read_page", page=title)); listed = await call(later, "inspect_memory", operation="review.queued_write")
            landed, kept = line in page, title in json.dumps(listed.get("items") or [])
            again = None if landed else code(await note(later, title, line)) or "saved"
            q = await call(later, "search_memory", query=title); copies = json.dumps(q).count(f'"{title}"')
        out.append((delay, "answered" if answered else "no answer", "landed" if landed else "listed" if kept else "NOT SAVED AND NOT LISTED", f"sent again: {again}")); print("   ", out[-1], "title seen", copies)
    lost = [o for o in out if o[2].startswith("NOT")]
    print(f"{'FAULT' if lost else 'OK'}    killed: {len(out)} saves cut off, {len(lost)} neither saved nor listed")

async def main():
    for f in (decisions, killed):
        try: await asyncio.wait_for(f(), 1100)
        except BaseException as e: print("?    ", f.__name__, type(e).__name__, str(e)[:300])
asyncio.run(main())

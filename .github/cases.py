"""Save cases, checked on a published release in a throwaway vault. Invented text only.
Prints one verdict per row: OK, FAULT (still there) or ? (the case could not be built)."""
import asyncio, json, os, sys
from pathlib import Path
from fastmcp import Client
from fastmcp.client.transports import StdioTransport
T = Path(os.environ["T"]); VAULT = T / "vault"
VERBOSE = os.environ.get("VERBOSE")

def data_of(result):
    data = result.structured_content or {}
    if not data and result.content:
        try: data = json.loads(result.content[0].text)
        except Exception: data = {"text": result.content[0].text}
    return data

def verdict(row, ok, text): print(f"{'?' if ok is None else 'OK' if ok else 'FAULT':5} {row:8} {text}", flush=True)
def code(d): return (d.get("error") or {}).get("code")
def ref_in(d):
    import re
    m = re.search(r"evermatter://queued-write/[0-9a-f]{32}", json.dumps(d)); return m and m.group(0)

async def main():
    transport = StdioTransport(sys.executable, [*([] if os.environ.get("PYTHONPATH") else ["-I"]), "-m", "evermatter", "--transport", "stdio"], env=dict(os.environ),
                               cwd=str(T / "work"), log_file=open(T / "server.log", "a"))
    async with Client(transport, timeout=60, init_timeout=90) as c:
        async def call(tool, **a):
            d = data_of(await c.call_tool(tool, a, raise_on_error=False))
            for k in ("store", "save_notice", "reporting_detail"): d.pop(k, None)
            if VERBOSE: print(f"   . {tool} {json.dumps(a)[:160]}\n     -> {json.dumps(d)[:700]}", flush=True)
            return d
        async def failed():
            d = await call("inspect_memory", operation="review.queued_write"); return d.get("items") or []
        async def case(row, fn):
            try: await fn()
            except Exception as e: verdict(row, None, f"{type(e).__name__}: {str(e)[:200]}")
        async def note(title, line):
            return await call("create_note", title=title, type="insight", content=f"{title} text.\n\n## Observations\n- [finding] {line}", unlinked_reason="test page")
        for _ in range(60):
            first = await note("Kettle repair", "The seam leaks after ten minutes.")
            if code(first) != "MUTATION_WARMING": break
            await asyncio.sleep(2)
        assert not code(first), first
        import evermatter; print("code", evermatter.__file__)
        await note("Lamp repair", "The lamp flickers when it is warm.")

        async def case_a():
            d = await call("edit_note", note="Kettle repair", action="replace_text", edits=[{"old_text": "leaks after ten", "new_text": "leaks after nine"}], observation="obs-1", why="wrong field")
            ref = ref_in(d); kept = [i for i in await failed() if "nine" in json.dumps(i)]
            verdict("case_a", bool(code(d) and (ref or kept)), f"refused {code(d)}; reference {'given' if ref else 'none'}; listed {bool(kept)}")
        async def case_l():
            out = []
            for a in ({"action": "replace_body", "body": "Kettle repair text, whole and new."}, {"action": "set_fields", "fields": {"room": "kitchen", "shelf": "two"}}):
                d = await call("edit_note", note="Kettle repair", why="a form it does not take", **a); out.append((a["action"], code(d) or "saved", bool(ref_in(d))))
            verdict("case_l", all(c == "saved" or r for _, c, r in out), "; ".join(f"{a}: {c}, reference {r}" for a, c, r in out))
        async def case_m():
            d = await call("add_observation", note="Lamp repair", category="finding", text="The cord is frayed.", links=[{"relation": "supports", "page": "No such page anywhere"}])
            ref = ref_in(d); e = await call("edit_note", note="Lamp repair", action="set_tags", tags=["light"], why="tag it"); await asyncio.sleep(1)
            state = await call("inspect_memory", operation="review.queued_write", arguments={"ref": ref}) if ref else {}
            verdict("case_m", None if not ref or code(e) else "replaced" not in json.dumps(state).lower() and "cord is frayed" in json.dumps(state), f"refused {code(d)}, tags {code(e) or 'saved'}; {str(state.get('user_summary'))[:110]}")
        async def case_n():
            await call("save_source", title="Fridge manual", content="Defrost it in May.", source_kind="manual")
            b = await call("save_source", title="Oven manual", content="Heat it to 200 degrees.", source_kind="manual")
            other = [p for p in VAULT.rglob("*.md") if "fridge" in p.name.lower()][0]
            other.write_text(other.read_text().replace("Defrost it in May.", "Defrost it in May and in October.")); await asyncio.sleep(8)
            p = await call("read_page", page="Oven manual")
            d = await call("save_source", title="Oven manual", content="Heat it to 180 degrees.", source_kind="manual",
                           options={"correction": {"supersedes": p.get("ref") or p.get("id"), "expected_hash": p.get("content_hash"), "reason": "The number was wrong."}})
            verdict("case_n", None if code(b) else not code(d) and "error" not in json.dumps(d).lower()[:60], f"beside a source changed by hand: {code(d) or json.dumps(d)[:120]}")
        async def case_b():
            await call("add_record", collection="Tool loans", new_collection={"natural_key": ["tool", "lent_on"]}, item={"tool": "saw", "lent_on": "2026-12-01"}, why="first")
            d = await call("add_record", collection="Tool loans", item={"tool": "drill", "lent_on": "not a date", "weight_kg": 2}, options={"new_fields": ["weight_kg"]}, why="bad date")
            s = await call("inspect_memory", operation="records.inspect", arguments={"collection": "Tool loans"})
            verdict("case_b", None if not code(d) else "weight_kg" not in json.dumps(s), f"refused {code(d)}; the new field {'stayed' if 'weight_kg' in json.dumps(s) else 'is not there'}")
        async def case_c():
            a = await call("add_record", collection="Seed swaps", new_collection={"natural_key": ["seed", "day"]}, item={"seed": "bean", "day": "2026-12-02"}, why="first")
            b = await call("add_record", collection="Seed swaps", item={"seed": "pea", "day": "2026-12-03"}, why="second, at once")
            q = {}
            for _ in range(20):
                q = await call("query_records", collection="Seed swaps")
                if q.get("total_matched") == 2: break
                await asyncio.sleep(0.5)
            verdict("case_c", not code(a) and not code(b) and q.get("total_matched") == 2, f"codes {code(a)}, {code(b)}; rows {q.get('total_matched')}")
        async def case_d():
            d = await call("edit_record", collection="Seed swaps", record="zzzzzzz.zzzz", changes={"seed": "broad bean"}, why="wrong id")
            ref = ref_in(d); q = await call("query_records", collection="Seed swaps"); rid = (q.get("rows") or [{}])[0].get("id")
            if not ref: return verdict("case_d", None, f"refused {code(d)} without a reference")
            r = await call("manage_memory", operation="review.redeem_save", arguments={"ref": ref, "overrides": {"record": rid}})
            q = await call("query_records", collection="Seed swaps")
            verdict("case_d", "broad bean" in json.dumps(q.get("rows")), f"finished with the right id: {code(r) or 'accepted'}")
        async def case_e():
            d = await call("add_observation", note="Kettle repair", category="finding", text="The handle is loose.", links=[{"relation": "supports", "page": "No such page anywhere"}])
            ref = ref_in(d)
            await call("add_observation", note="Kettle repair", category="finding", text="The lid fits well.")
            await asyncio.sleep(1); items = json.dumps(await failed())
            state = await call("inspect_memory", operation="review.queued_write", arguments={"ref": ref}) if ref else {}
            verdict("case_e", None if not ref else "replaced" not in json.dumps(state).lower() and "handle is loose" in json.dumps(state), f"refused {code(d)}; state after the page changed: {str(state.get('user_summary'))[:120]}")
        async def case_f():
            d = await call("save_source", title="Kettle manual", content="Use soft water only.")
            ref = ref_in(d)
            if not ref: return verdict("case_f", None, f"{code(d) or 'saved at once'}; no refusal with a reference")
            r = await call("manage_memory", operation="review.redeem_save", arguments={"ref": ref, "overrides": {"source_kind": "manual"}})
            p = await call("read_page", page="Kettle manual")
            verdict("case_f", "soft water" in json.dumps(p), f"refused {code(d)}, sent again: {code(r) or str(r.get('user_summary'))[:90]}")
        async def case_g():
            hits = [p for p in VAULT.rglob("*.md") if "lamp" in p.name.lower()]
            text = hits[0].read_text(); hits[0].write_text(text.replace("---\n", "---\ntags: [one]\ntags: [two]\n", 1)); await asyncio.sleep(8)
            d = await note("Chair repair", "The left leg is short."); e = await call("add_observation", note="Kettle repair", category="finding", text="The base is flat.")
            p = await call("read_page", page="Chair repair")
            verdict("case_g", not code(d) and not code(e) and "left leg" in json.dumps(p), f"beside a page with a repeated key: new note {code(d) or 'saved'}, new line {code(e) or 'saved'}")
        async def case_h():
            a = await call("create_note", title="Ladder care", type="skill", content="Oil the hinges in spring.")
            ref = ref_in(a)
            def open_refs(items): return [i["ref"] for i in items if not i.get("superseded")]
            before = ref in open_refs(await failed())
            b = await call("create_note", title="Ladder care", type="skill", content="Oil the hinges in spring.", fields={"summary": "Use when a ladder squeaks."})
            await asyncio.sleep(2); after = ref in open_refs(await failed())
            async with Client(StdioTransport(sys.executable, ["-I", "-m", "evermatter", "--transport", "stdio"], env=dict(os.environ), cwd=str(T / "work"), log_file=open(T / "server2.log", "a")), timeout=60, init_timeout=90) as later:
                raw = data_of(await later.call_tool("search_memory", {"query": "lamp"}, raise_on_error=False)); told = json.dumps(raw.get("save_notice") or "")
            verdict("case_h", None if not before or code(b) else not after and "adder care" not in told, f"refused {code(a)}, then {code(b) or 'saved'}; open before {before}, after {after}; a later chat is told of it: {'adder care' in told}; its notice: {told[:160]}")
        async def case_k():
            body = "Rug repair text.\n\n## Observations\n- [finding] The fringe is loose."
            a = await call("create_note", title="Rug repair", type="insight", content=body); ref = ref_in(a)
            before = ref in [i["ref"] for i in await failed() if not i.get("superseded")]
            b = await call("create_note", title="Rug repair", type="insight", content=body, unlinked_reason="test page"); await asyncio.sleep(2)
            after = ref in [i["ref"] for i in await failed() if not i.get("superseded")]
            verdict("case_k", None if not before or code(b) else not after, f"no link reason: refused {code(a)}, then {code(b) or 'saved'}; open before {before}, after {after}")
        async def case_i():
            d = await call("inspect_memory", operation="records.describe"); found = []
            def walk(o):
                if isinstance(o, dict): [walk(v) for v in o.values()]
                elif isinstance(o, list): [walk(v) for v in o]
                elif isinstance(o, str) and "semantic_profile: planning" in o: found.append(o)
            walk(d)
            if not found: return verdict("case_i", None, "records.describe gave no planning example")
            path = "Planning/Chores/_collection.md"
            m = await call("manage_memory", operation="plans.create", arguments={"manifest_path": path, "manifest_text": found[0], "why": "test plan"})
            a = await call("add_plan_item", collection=path, item={"title": "Return the ladder"}, why="keep it")
            if code(m) or code(a): return verdict("case_i", None, f"plan {code(m)}, item {code(a)}")
            e = await call("edit_plan_item", collection=path, plan_item=a.get("id"), status="completed", why="it is finished")
            q = await call("query_plan_items", collection=path)
            verdict("case_i", not code(e) and "completed" in json.dumps(q.get("rows")), f"done in one call: {code(e) or 'accepted'}")
        async def case_j():
            a = await call("save_source", title="Stove manual", content="Clean the filter each month.", source_kind="manual")
            p = await call("read_page", page="Stove manual"); h = p.get("content_hash"); ref = p.get("ref") or a.get("ref") or p.get("id")
            if code(a) or not h: return verdict("case_j", None, f"first save {code(a)}; hash {bool(h)}; keys {sorted(p)[:14]}")
            d = await call("save_source", title="Stove manual", content="Clean the filter each week.", source_kind="manual",
                           options={"correction": {"supersedes": ref, "expected_hash": h, "reason": "The month was wrong."}})
            await asyncio.sleep(1); q = await call("search_memory", query="clean the filter each week")
            verdict("case_j", not code(d) and "each week" in json.dumps(q), f"corrected: {code(d) or 'saved'}; found {'each week' in json.dumps(q)}")
        async def pressed(work):
            """Runs `work` while twelve other saves press on the store."""
            stop = asyncio.Event()
            async def press(k):
                n = 0
                while not stop.is_set(): n += 1; await note(f"Press {k} {n}", f"Pressed line {k} {n}.")
            others = [asyncio.create_task(press(k)) for k in range(12)]; await asyncio.sleep(3)
            try: return await work()
            finally:
                stop.set(); await asyncio.gather(*others, return_exceptions=True)
        async def settle(ref):
            s = {}
            for _ in range(40):
                s = await call("inspect_memory", operation="review.queued_write", arguments={"ref": ref})
                if s.get("state") in ("applied", "failed", "superseded", "dismissed", "unknown") : break
                await asyncio.sleep(1)
            return s
        async def case_o():
            d = await call("inspect_memory", operation="records.describe"); found = []
            def walk(o):
                if isinstance(o, dict): [walk(v) for v in o.values()]
                elif isinstance(o, list): [walk(v) for v in o]
                elif isinstance(o, str) and "semantic_profile: planning" in o: found.append(o)
            walk(d); path = "Planning/Errands/_collection.md"
            await call("manage_memory", operation="plans.create", arguments={"manifest_path": path, "manifest_text": found[0], "why": "test plan"})
            a = await call("add_plan_item", collection=path, item={"title": "Post the parcel"}, why="keep it")
            async def work(): return [await call("edit_plan_item", collection=path, plan_item=a.get("id"), changes={"status": "sleepy"}, why="a status that is not allowed") for _ in range(4)]
            got = await pressed(work); late = [ref_in(x) for x in got if not code(x)]
            verdict("case_o", None if code(a) else all(code(x) for x in got), f"a value that is not allowed, beside other saves: {[code(x) or 'accepted' for x in got]}; queued {len([r for r in late if r])}")
        async def case_p():
            async def work():
                out = []
                for n in range(6):
                    s = await call("save_source", title=f"Fern guide {n}", content=f"Water it on day {n}.", source_kind="manual")
                    o = await call("add_observation", note="Lamp repair", category="finding", text=f"The shade is loose, look {n}.", links=[{"relation": "supports", "page": f"Fern guide {n}"}])
                    out.append((n, s, o))
                return out
            got = await pressed(work); rows = []
            for n, s, o in got:
                for d in (s, o):
                    if ref_in(d) and not code(d): d["end"] = (await settle(ref_in(d))).get("state")
                rows.append((code(s) or s.get("end") or "saved", code(o) or o.get("end") or "saved"))
            page = json.dumps(await call("read_page", page="Lamp repair")); there = [n for n in range(6) if f"look {n}." in page]
            lost = [n for n, s, o in got if n not in there and not ref_in(o)]
            verdict("case_p", len(there) == 6, f"a relation to a source made a moment ago, beside other saves: (source, line) {rows}; lines on the page {there}; lost without a reference {lost}")
        def store():
            import sqlite3
            for root in (T / "ev", T / "state", T / "vault"):
                for f in root.rglob("*"):
                    try:
                        if f.is_file() and f.open("rb").read(15) == b"SQLite format 3":
                            con = sqlite3.connect(f"file:{f}?mode=ro", uri=True); hit = con.execute("SELECT 1 FROM sqlite_master WHERE name='store_pages'").fetchone(); con.close()
                            if hit: return f
                    except Exception: pass
        async def case_q():
            await call("add_record", collection="Tool swaps", new_collection={"natural_key": ["tool"]}, item={"tool": "saw", "place": "shed"}, why="first")
            d = await call("add_record", collection="Tool swaps", item={"tool": "saw", "place": "attic", "weight_kg": 2}, options={"new_fields": ["weight_kg"]}, why="the same key, other values, a new field")
            s = json.dumps(await call("inspect_memory", operation="records.inspect", arguments={"collection": "Tool swaps"})) + json.dumps((await call("query_records", collection="Tool swaps")))
            verdict("case_q", None if not code(d) else "weight_kg" not in s, f"row whose key exists, with a new field: {code(d) or 'accepted'}; the new field {'stayed' if 'weight_kg' in s else 'is not there'}")
        async def case_r():
            import sqlite3
            for hold in (4, 9, 14):
                s = await call("save_source", title=f"Moss guide {hold}", content=f"Mist it for {hold} minutes.", source_kind="manual")
                con = sqlite3.connect(store(), timeout=30, isolation_level=None); con.execute("BEGIN IMMEDIATE")
                async def let_go(): await asyncio.sleep(hold); con.execute("ROLLBACK"); con.close()
                free = asyncio.create_task(let_go())
                try: o = await asyncio.wait_for(call("add_observation", note="Lamp repair", category="finding", text=f"The hook is bent, look {hold}.", links=[{"relation": "supports", "page": f"Moss guide {hold}"}]), 58)
                except Exception as e: o = {"error": {"code": type(e).__name__}}
                await free; end = (await settle(ref_in(o))).get("state") if ref_in(o) else None
                await asyncio.sleep(3); there = f"look {hold}." in json.dumps(await call("read_page", page="Lamp repair"))
                verdict("case_r", there, f"relation to a new source, store held {hold} s: source {code(s) or 'saved'}, line {code(o) or 'accepted'}, {'queued' if ref_in(o) else 'no reference'}, end {end}; on the page {there}")
        async def planning():
            d = await call("inspect_memory", operation="records.describe"); found = []
            def walk(o):
                if isinstance(o, dict): [walk(v) for v in o.values()]
                elif isinstance(o, list): [walk(v) for v in o]
                elif isinstance(o, str) and "semantic_profile: planning" in o: found.append(o)
            walk(d); return found[0]
        async def case_t():
            text = await planning()
            for name in ("Chores: home", "Chores.", "Chores ", "Chores & home"):
                path = f"Planning/{name}/_collection.md"
                m = await call("manage_memory", operation="plans.create", arguments={"manifest_path": path, "manifest_text": text, "why": "test plan"})
                await asyncio.sleep(12); there = (VAULT / "Knowledge Base" / path).exists() or (VAULT / path).exists()
                message = str((m.get("error") or {}).get("message"))[:160]
                verdict("case_t", bool(code(m)) or there, f"collection in the folder {name!r}: {code(m) or 'accepted'}, file {'written' if there else 'not written'}; {message}")
        async def case_u():
            pic = VAULT / "Knowledge Base/Evidence/fern.png"; pic.parent.mkdir(parents=True, exist_ok=True)
            pic.write_bytes(bytes.fromhex("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000001e221bc330000000049454e44ae426082")); await asyncio.sleep(8)
            async def work(): return [await call("add_observation", note="Kettle repair", category="finding", text=f"The spout drips, look {n}.", links=[{"relation": kind, "page": "Knowledge Base/Evidence/fern.png"}]) for n, kind in enumerate(("evidence", "supports", "no_such_relation"))]
            got = await pressed(work); page = json.dumps(await call("read_page", page="Kettle repair")); ok = []
            for n, d in enumerate(got):
                end = (await settle(ref_in(d))).get("state") if ref_in(d) and not code(d) else None
                ok.append((code(d) or "accepted", end, f"look {n}." in page, "remedy" if (d.get("error") or {}).get("remediation") or (d.get("error") or {}).get("next_action") else "no remedy"))
            verdict("case_u", all(c != "accepted" or there for c, _, there, _ in ok), f"a line that names a picture, beside other saves: {ok}")
        for row, fn in (("case_u", case_u), ("case_t", case_t)):
            await case(row, fn)
asyncio.run(main())

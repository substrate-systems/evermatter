"""Measure conversations on a disposable Linux cell over authenticated MCP HTTP.

Run with the embeddings-onnx extra and the image's encoder already cached, or
pass --lexical for a separate, explicitly model-free measurement. Each batch
gets a new vault, a new process and a test bearer. Output belongs off tree.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import re
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

from cell_memory_profile import ROOT, cell_environment, read_peak_rss, read_smaps_rollup
from synth_vault import gen_collection_fixture, gen_dense_vault

CLOCK = time.perf_counter
PROFILE = ROOT / "benchmarks/mcp-read-latency/profile.json"
WRITES = ("create_note", "edit_note", "add_record", "add_observation")
AFTER = "recall_after_save"


def seed(root, size, store):
    """Reuse the nested cell scaffold and the MCP read gate's Records schema."""
    from evermatter import cell_init, record_formats, structured_collections
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import mode

    with library_scope():
        cell_init.run_cell_init(root, host_root=root.parent / "home")
        profile = json.loads(PROFILE.read_text())
        profile["records"].update(collections=3, rows=max(24, size * 3 // 4))
        profile["planning"]["collections"] = 0
        rels = gen_dense_vault(root, size, links_per_note=5, seed=profile["seed"], ids=True, observations=True)
        rng = random.Random(profile["seed"])
        for i, rel in enumerate(rels):
            site = f"watercourse{i:05d}"
            path = root / rel
            paragraphs = []
            for visit in range(rng.randint(2, 5)):
                depth = rng.randint(10, 90)
                bank = rng.choice(("north", "south", "east", "west"))
                paragraphs.append(
                    f"At {site} on visit {visit + 1}, the channel was {depth} cm deep by the {bank} bank. "
                    "We marked the high water line on the nearest post and measured the distance to the reeds. "
                    f"The lower gauge was {rng.randint(2, 9)} metres downstream. "
                    "Check it again before the next rainfall and compare both readings with the field sketch."
                )
            path.write_text(path.read_text().replace("## Related", "\n\n".join(paragraphs) + "\n\n## Related"))
        groups = gen_collection_fixture(profile)["records"]
        for group in groups:
            path = root / group["manifest_path"]
            (path.parent / "Entries").mkdir(parents=True)
            path.write_text(group["manifest_text"].replace(
                "\n---\n\n", "\nitem_filename: {version: 1, fields: [slug]}\n"
                "item_presentation: {version: 1, title: slug, summary: [category, amount, logged_on]}\n---\n\n",
            ))
            manifest = structured_collections.load_manifest(root, path)
            occupied = set()
            for item in group["items"]:
                key = structured_collections.derived_item_key(manifest, item)
                identity = uuid.uuid5(uuid.UUID(group["id"]), item["slug"]).hex[:24]
                text = record_formats.render_markdown_item(manifest, item, key, "", identity, resolve_relationship=None)
                rel = structured_collections.render_item_path(manifest, item, key, occupied_paths=occupied)
                occupied.add(rel)
                (root / rel).write_text(text)
        if store:
            prepare_store(root)
        if mode.store_mode_active(root) != store:
            raise RuntimeError("The fixture did not enter the requested mode")
        (root.parent / "fixture.json").write_text(json.dumps({
            "pages": rels, "rows": [len(group["items"]) for group in groups],
            "groups": [group["manifest_path"] for group in groups], "mode": mode.state(root),
        }))


def prepare_store(root):
    """Prepare a fresh offline fixture before the cloud process exists."""
    from evermatter import cell_lease, writer_lease
    from evermatter.vault_store.default_migration import migrate_new_vault

    coordinator = cell_lease.embed_over(
        cell_lease.database_path(root), role="fixture", vault_id=os.environ["EVERMATTER_CLOUD_CELL_ID"],
        operator=True, env=os.environ,
    )
    try:
        migrate_new_vault(root, why="Seed a temporary benchmark vault")
    finally:
        writer_lease.get_manager().close()
        coordinator.close()


def conversation(fixture, i):
    pages = fixture["pages"]
    index = (i * 37) % len(pages)
    site = f"watercourse{index:05d}"
    label = f"Survey {i:05d}"
    group = fixture["groups"][i % len(fixture["groups"])]
    slug = f"check-{i:05d}"
    line = f"The first reading for {label} needs checking."
    reason = "This is a field measurement."
    yield "recall_context", {"turn": f"What do we know about the gauge at {site} for survey {i}?"}
    yield "search_memory", {"query": f"{site} bank depth survey {i}"}
    yield "create_note", {
        "title": label, "content": f"# {label}\n\n{line}\n\n## Observations\n\n- [fact] Measured at {site}.\n",
        "unlinked_reason": reason, "detail": "full",
    }
    yield "read_page", {"page": pages[index] if i < len(pages) else label}
    yield "edit_note", {
        "note": label, "action": "replace_text", "old_text": line,
        "new_text": f"The gauge for {label} has been checked.", "why": reason, "detail": "full",
    }
    yield "add_record", {
        "collection": group, "why": reason, "detail": "full",
        "item": {"slug": slug, "category": f"category-{i % 6}", "amount": i % 500 + 1, "logged_on": "2026-03-01"},
    }
    yield "query_records", {"collection": group, "filters": [{"column": "slug", "op": "eq", "value": slug}]}
    yield "add_observation", {
        "note": label, "category": "fact", "text": f"The spare gauge for {label} is on the west bank.",
        "unlinked_reason": reason, "detail": "full",
    }
    yield AFTER, {"turn": f"Where did we leave the spare gauge for {label} at {site}?"}


def flags(data):
    """Count each incomplete reply once, including a partial nested recall lane."""
    found = set()
    if isinstance(data, dict):
        for key, value in data.items():
            if key in {"warming", "partial", "rebuilding", "incomplete", "timed_out", "degraded",
                       "request_budget", "index_stale", "derived_pending", "truncated"} and value:
                found.add(key)
            if key in {"state", "status", "code", "reason", "graph_sync", "outcome"} and isinstance(value, str):
                if value.lower() in {"partial", "incomplete", "warming", "rebuilding", "building", "lagging",
                                     "pending", "task_refresh", "index_warming", "degraded", "timed_out",
                                     "unavailable", "mutation_warming", "index_building", "task_lookup_budget",
                                     "lane_truncated", "task_candidates_truncated", "lane_failed"}:
                    found.add(value)
            if key == "complete" and value is False:
                found.add("incomplete")
            found.update(flags(value))
    elif isinstance(data, list):
        for item in data:
            found.update(flags(item))
    return found


def problem(name, result, data):
    if result.is_error or data.get("error") or data.get("success") is False:
        error = data.get("error")
        return (error.get("code") if isinstance(error, dict) else None) or "tool_error"
    if name in WRITES:
        operational = (data.get("diagnostics") or {}).get("operational") or {}
        if "committed" not in (operational.get("state"), data.get("state"), data.get("outcome")):
            return "unconfirmed"
    elif name == "query_records" and data.get("total_matched") != 1:
        return "missing_row"
    elif name == "read_page" and not (data.get("body") or data.get("text") or data.get("content")):
        return "missing_body"
    elif name == "search_memory" and not data.get("hits"):
        return "no_hits"
    elif name == "recall_context" and "abstained" not in data:
        return "no_recall"


class Meter:
    def __init__(self):
        self.delay = False
        self.seen = set()
        self.samples = defaultdict(list)
        self.errors = Counter()
        self.limited = Counter()
        self.reasons = Counter()
        self.example = set()
        self.causes = Counter()
        self.resent = defaultdict(list)

    async def inject(self, request):
        if self.delay and request.method == "POST":
            event = json.loads(await request.aread())
            if event.get("method") == "tools/call" and event["params"]["name"] == "read_page":
                await asyncio.sleep(0.3)

    async def call(self, client, key, arguments, *, record=True, again=False):
        name = "recall_context" if key == AFTER else key
        signature = json.dumps([name, arguments], sort_keys=True)
        if signature in self.seen and not again:
            raise RuntimeError(f"Duplicate {key} request")
        self.seen.add(signature)
        start = CLOCK()
        result = await client.call_tool(name, arguments, raise_on_error=False)
        ms = (CLOCK() - start) * 1000
        data = result.structured_content or result.data or {}
        if isinstance(data, dict) and isinstance(data.get("result"), (dict, list)):
            data = data["result"]
        if isinstance(data, list):
            data = {"hits": data}
        if not isinstance(data, dict):
            data = {}
        error = problem(name, result, data)
        limits = flags(data)
        if record:
            self.samples[key].append(ms)
            self.limited[key] += bool(limits)
            self.reasons.update(limits)
            if error:
                self.errors[key] += 1
                self.reasons[error] += 1
                if error in BUSY:
                    facts = data["error"].get("diagnostics") or {}
                    self.causes[(key, facts.get("busy_cause"), facts.get("holder_operation"))] += 1
                if key not in self.example:
                    self.example.add(key)
                    print("unexpected", key, error, sorted(data)[:18], str(data.get("error"))[:180])
        return ms, error, limits, data

    def report(self, label):
        for key, times in self.samples.items():
            ordered = sorted(times)
            p95 = ordered[math.ceil(0.95 * len(times)) - 1]
            print(label, key, len(times), round(statistics.median(times), 2), round(p95, 2),
                  round(max(times), 2), self.errors[key], self.limited[key])
        print(label, "reasons", dict(self.reasons))
        print(label, "busy", dict(self.causes), "seconds until a refused save landed", dict(self.resent))


async def control(client, fixture, meter):
    # Alternate which member of a pair gets a delayed HTTP send. Keep both out of the main sample.
    deltas = defaultdict(list)
    for pair in range(10):
        for arm in (pair % 2, 1 - pair % 2):
            meter.delay = bool(arm)
            for key, arguments in conversation(fixture, 10000 + 2 * pair + arm):
                ms, error, _, _ = await meter.call(client, key, arguments, record=False)
                if error:
                    raise RuntimeError(f"Control {key} returned {error}")
                if len(deltas[key]) == pair:
                    deltas[key].append(ms if arm else -ms)
                else:
                    deltas[key][-1] += ms if arm else -ms
    meter.delay = False
    observed = {key: round(statistics.median(values), 1) for key, values in deltas.items()}
    passed = all(abs(delta - (300 if key == "read_page" else 0)) < 100 for key, delta in observed.items())
    print("control", passed, observed)
    return passed


KINDS = ("create_note", "edit_note", "add_record", "add_observation")
BUSY = ("COLLECTION_STORE_BUSY", "MUTATION_BUSY", "MUTATION_WARMING")
# The server under test, with the seconds at which each warm component became ready and each warm step ran.
WATCHED = """
import os, time
began = time.monotonic()
def tell(what):
    with open(os.environ["CELL_READY_LOG"], "a") as log:
        log.write(f"{what}={time.monotonic() - began:.1f} ")
from evermatter import readiness, warmup
mark, run = readiness.mark_ready, warmup._run_step
def marked(component):
    tell(component)
    return mark(component)
def stepped(durations, name, step):
    tell(name + ":begins")
    result = run(durations, name, step)
    tell(name + ":ends")
    return result
readiness.mark_ready, warmup._run_step = marked, stepped
from evermatter.__main__ import main
main()
"""


def one_save(fixture, visit, kind, number):
    """A valid save that carries a mark of its own. Number 0 is sent again until it lands; the others are sent once."""
    mark = f"sighting-{visit}-{number}-{KINDS.index(kind)}"
    page = fixture["pages"][1 + visit * 40 + number * 4 + KINDS.index(kind)]
    label = f"Arrival {visit} {number}"
    reason = "This is a field measurement."
    arguments = {
        "create_note": {"title": label, "unlinked_reason": reason, "detail": "full",
                        "content": f"# {label}\n\nThe visit has begun.\n\n## Observations\n\n- [fact] We noted {mark}.\n"},
        "edit_note": {"note": page, "action": "replace_text", "old_text": "on visit 1, the channel",
                      "new_text": f"on visit 1, {mark}, the channel", "why": reason, "detail": "full"},
        "add_record": {"collection": fixture["groups"][0], "why": reason, "detail": "full",
                       "item": {"slug": mark, "category": "category-1", "amount": 7, "logged_on": "2026-03-01"}},
        "add_observation": {"note": page, "category": "fact", "text": f"We noted {mark} on the west bank.",
                            "unlinked_reason": reason, "detail": "full"},
    }[kind]
    return {"mark": mark, "kind": kind, "visit": visit, "number": number, "arguments": arguments, "refusals": 0,
            "where": label if kind == "create_note" else page, "reply": None, "redeem": None, "arrived": None}


async def arrive(client, health, process, fixture, visit, cold, ready_log):
    """Save from the moment the cell admits traffic, then follow every save to its end."""
    said = Counter()

    def now():
        return round(CLOCK() - cold, 2)

    async def ask(name, arguments):
        began = CLOCK()
        result = await client.call_tool(name, arguments, raise_on_error=False)
        data = result.structured_content or result.data or {}
        data = data.get("result", data) if isinstance(data, dict) else {}
        data = data if isinstance(data, dict) else {}
        return data, problem(name, result, data), round((CLOCK() - began) * 1000)

    async def there(save):
        if save["kind"] == "add_record":
            data, _, _ = await ask("query_records", {"collection": fixture["groups"][0], "filters": [
                {"column": "slug", "op": "eq", "value": save["mark"]}]})
            save["rows"] = data.get("total_matched")
            return bool(save["rows"])
        data, _, _ = await ask("read_page", {"page": save["where"]})
        return save["mark"] in json.dumps(data)

    async def send(save):
        """One send. The reply is landed, queued, kept, not kept, or the code of another refusal."""
        data, error, ms = await ask(save["kind"], save["arguments"])
        body = data.get("error") if isinstance(data.get("error"), dict) else {}
        facts = body.get("diagnostics") or {}
        if error is None:
            reply = "landed"
            save["arrived"] = now()
        elif error == "unconfirmed" and data.get("queued_write"):
            reply = "queued"
        elif error in BUSY:
            kept = facts.get("kept")
            reply = "kept" if isinstance(kept, dict) else "not kept"
            save["redeem"] = kept.get("redeem") if isinstance(kept, dict) else save["redeem"]
            save["refusals"] += 1
        else:
            reply = error
        save["first"] = save.get("first") or reply
        save["reply"] = reply
        read = re.sub(r"[0-9]+", "#", str(body.get("message") or data.get("user_summary")))[:330]
        said[(reply, read)] += 1
        shown = {key: facts[key] for key in ("producer_message", "busy_cause", "caller_wait_seconds",
                 "holder_operation", "holder_age_seconds", "not_kept") if key in facts}
        print("sent", visit, save["kind"], save["number"], "at_s", now(), "ms", ms, reply, shown,
              str(data)[:500] if reply not in ("landed", "queued", "kept", "not kept") else "")
        if data.get("unsettled_writes") and not said["told"]:
            said["told"] += 1
            print("told later", visit, save["kind"], str(data["unsettled_writes"])[:900])
        return reply

    while (await health.get("http://127.0.0.1:8766/health/ready")).status_code != 200:
        if process.poll() is not None or CLOCK() - cold > 900:
            raise RuntimeError("The cell did not admit traffic")
        await asyncio.sleep(0.2)
    print("arrival", visit, fixture["mode"], "admits_s", now())
    again = [one_save(fixture, visit, kind, 0) for kind in KINDS]
    saves = list(again)
    once = Counter()
    while again and CLOCK() - cold < 1500:
        for save in list(again):
            reply = await send(save)
            if reply not in ("kept", "not kept"):
                again.remove(save)
            elif once[save["kind"]] < 3:
                once[save["kind"]] += 1
                single = one_save(fixture, visit, save["kind"], once[save["kind"]])
                saves.append(single)
                await send(single)
        await asyncio.sleep(1)
    print("open", visit, fixture["mode"], "at_s", now(), "unfinished", [save["kind"] for save in again])
    # Nobody sends these again. What arrives now arrives by itself.
    limit = CLOCK() + 90
    waiting = [save for save in saves if save["arrived"] is None]
    while waiting and CLOCK() < limit:
        for save in list(waiting):
            if await there(save):
                save["arrived"] = now()
                save["alone"] = True
                waiting.remove(save)
        await asyncio.sleep(3)
    for save in waiting:
        if save["redeem"]:
            data, _, ms = await ask(save["redeem"]["tool"], save["redeem"]["arguments"])
            landed = await there(save)
            save["redeemed"] = "there" if landed else "LOST"
            print("redeem", visit, save["kind"], save["number"], "at_s", now(), "ms", ms, save["redeemed"],
                  str(data.get("user_summary") or data)[:300])
    outcome = Counter()
    for save in saves:
        end = ("landed when sent" if save["reply"] == "landed" else "arrived alone" if save.get("alone")
               else f"after its redeem {save['redeemed']}" if save.get("redeemed") else "NEVER ARRIVED")
        outcome[(save["kind"], "sent again" if save["number"] == 0 else "sent once", f"first {save['first']}",
                 f"last {save['reply']}", end)] += 1
        if save["number"] == 0 or save.get("alone"):
            print("end", visit, fixture["mode"], save["kind"], save["number"], "refused", save["refusals"],
                  "arrived_s", save["arrived"], end)
        fixture.setdefault("sent", []).append({
            "mark": save["mark"], "kind": save["kind"], "due": end != "NEVER ARRIVED"})
        if save["kind"] == "add_record" and end != "NEVER ARRIVED":
            await there(save)
            print("rows", visit, save["mark"], save["rows"])
    for key, count in sorted(outcome.items()):
        print("outcome", visit, fixture["mode"], count, *key, sep=" | ")
    said.pop("told", None)
    for (reply, read), count in said.most_common(10):
        print("read", visit, fixture["mode"], count, reply, read, sep=" | ")
    fixture["added"] = fixture.get("added", 0) + sum(
        bool(save.get("rows")) for save in saves)
    print("ready", visit, fixture["mode"], ready_log.read_text() if ready_log.exists() else None)
    print("warm", visit, "at_s", now(), "peak", read_peak_rss(process.pid))
    await asyncio.sleep(30)
    print("rest", visit, "rss", (read_smaps_rollup(process.pid) or {}).get("rss_bytes"))


def count_marks(root, sent, store):
    """After both processes ended: how many pages hold each mark, and how often."""
    held = defaultdict(list)

    def look(rel, body):
        if "sighting-" in body:
            for save in sent:
                if found := len(re.findall(re.escape(save["mark"]) + r"(?![0-9-])", body)):
                    held[save["mark"]].append((rel, found))

    if store:
        from evermatter.governance.principal import library_scope
        from evermatter.vault_store import read

        with library_scope(), read.snapshot(root) as view:
            for page in view.page_sources():
                look(page.meta.path, page.body.decode(errors="replace"))
    else:
        for file in root.rglob("*.md"):
            look(str(file.relative_to(root)), file.read_text(errors="replace"))
    exact = Counter()
    for save in sent:
        places = held[save["mark"]]
        # A row need not be a page in the store. Its live count stands in the "rows" lines.
        good = (len(places) <= 1 if save["kind"] == "add_record" else [n for _, n in places] == [1]) if save["due"] else not places
        exact[(save["kind"], "due" if save["due"] else "not due", "as due" if good else "WRONG")] += 1
        if not good:
            print("mark", save, places[:4])
    print("counted", "store" if store else "file", dict(exact))


async def exercise(env, process, fixture, meter, indices, cold, deadline, check, visit=None, log=None):
    import httpx2 as httpx
    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    def factory(headers=None, timeout=None, auth=None, **_):
        return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth, trust_env=False,
                                 event_hooks={"request": [meter.inject]})

    async with httpx.AsyncClient(trust_env=False, timeout=5) as health:
        while CLOCK() < deadline and process.poll() is None:
            try:
                status = await health.get("http://127.0.0.1:8765/health")
                if status.status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.1)
        else:
            raise RuntimeError("The cell did not listen")
    headers = {"Authorization": "Bearer " + env["EVERMATTER_CLOUD_CELL_TOKEN"]}
    transport = StreamableHttpTransport("http://127.0.0.1:8765/mcp", headers=headers, httpx_client_factory=factory)
    async with Client(transport, timeout=120) as client:
        if visit is not None:
            async with httpx.AsyncClient(trust_env=False, timeout=30) as health:
                await arrive(client, health, process, fixture, visit, cold, log)
            if not indices:
                return True
        start = indices.start
        args = {"turn": f"What do we know about the river gauges before field visit {start}?"}
        ms, problem_code, limits, _ = await meter.call(client, "recall_context", args, record=False)
        print("cold", start, round(ms, 2), round(CLOCK() - cold, 3), problem_code, sorted(limits))
        n = len(fixture["pages"])
        proof = [n - 1, 0, n // 2]
        attempts = 0
        while proof and CLOCK() < deadline:
            target = proof[0]
            args = {"query": f"watercourse{target:05d} visit {start} gauge check {attempts}"}
            _, error, _, data = await meter.call(client, "search_memory", args, record=False)
            attempts += 1
            if not error and Path(fixture["pages"][target]).stem in json.dumps(data.get("hits")):
                proof.pop(0)
            else:
                if attempts in (1, 10):
                    print("probe", error, sorted(data), str(data.get("hits"))[:240])
                await asyncio.sleep(1)
        if proof:
            raise RuntimeError("Could not retrieve all imported markers")
        searchable = round(CLOCK() - cold, 3)
        async with httpx.AsyncClient(trust_env=False, timeout=30) as health:
            ready = (await health.get("http://127.0.0.1:8766/health/ready")).json()
        if ready.get("vault_store", {}).get("mode") != fixture["mode"]:
            raise RuntimeError("The serving process did not confirm the requested page store")
        print("searchable", start, searchable, attempts, fixture["mode"], ready.get("retrieval", {}).get("state"),
              ready.get("matrix_warm", {}).get("state"))
        for group, count in zip(fixture["groups"], fixture["rows"], strict=True):
            _, _, _, data = await meter.call(client, "query_records", {
                "collection": group, "limit": 1 + start // 20,
            }, record=False)
            if data.get("total_matched") != count + (fixture.get("added", 0) if group == fixture["groups"][0] else 0):
                raise RuntimeError(f"Seed rows missing: {count} vs {data.get('total_matched')} {data.get('error')}")
        for i in indices:
            if CLOCK() >= deadline:
                break
            for key, arguments in conversation(fixture, i):
                _, error, _, data = await meter.call(client, key, arguments)
                # After an arrival, do what the reply asks: wait, then send the same save again. Only the first send counts.
                began = CLOCK()
                while visit is not None and error in BUSY and CLOCK() - began < 60:
                    await asyncio.sleep((data["error"].get("retry") or {}).get("after_s") or 1)
                    _, error, _, data = await meter.call(client, key, arguments, record=False, again=True)
                    if error not in BUSY:
                        meter.resent[key].append(round(CLOCK() - began, 1))
            if visit is None and i == 2 and sum(meter.errors.values()) >= 3:
                raise RuntimeError("Repeated errors in the first conversations")
            if (i + 1) % 50 == 0:
                print("progress", i + 1, round(CLOCK() - cold, 1))
        if check:
            return await control(client, fixture, meter)
        return True


def phases(directory, label):
    """Report server spans for the slowest requests. Nested spans overlap."""
    path = directory / "ledger.jsonl"
    if not path.exists():
        print(label, "ledger absent")
        return
    by_tool = defaultdict(list)
    for line in path.read_text().splitlines():
        row = json.loads(line)
        if row.get("total_ms", 0) >= 800:
            by_tool[row["tool"]].append(row)
    for tool, rows in by_tool.items():
        worst = max(rows, key=lambda row: row["total_ms"])
        print(label, "slow", tool, len(rows), round(worst["total_ms"]),
              " ".join(f"{span['name']}={round(span['ms'])}" for span in worst["spans"][:6]))


def batch(size, store, indices, meter, args, deadline):
    with tempfile.TemporaryDirectory() as work:
        here = Path(work)
        (here / "tmp").mkdir()
        env = cell_environment(here, encoder="onnx", base={"PATH": os.environ["PATH"]})
        env.update(EVERMATTER_CLOUD_RESOURCE_POLICY="service-v1", EVERMATTER_DISABLE_CLIP="1",
                   EVERMATTER_CLOUD_HEALTH_PORT="8766", EVERMATTER_LOG_MAX_MB="100",
                   EVERMATTER_PASSAGE_MATRIX_BYTES=str(512 << 20),
                   ORT_DISABLE_TELEMETRY="1", HF_HOME=os.environ.get("HF_HOME", env["HF_HOME"]))
        if args.lexical:
            env["EVERMATTER_DISABLE_EMBEDDINGS"] = "1"
        # Create both fixtures offline. Only the serving process takes the cloud settings.
        offline = {k: v for k, v in env.items() if k not in (
            "EVERMATTER_CLOUD_CELL", "EVERMATTER_CLOUD_CELL_TOKEN", "EVERMATTER_CLOUD_RESOURCE_POLICY",
        )}
        prep = CLOCK()
        command = [sys.executable, "-c", "from cell_latency import seed, Path, sys; "
                   "seed(Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3] == 'store')",
                   str(here / "vault"), str(size), "store" if store else "file"]
        subprocess.run(command, cwd=Path(__file__).parent, env=offline, check=True, stdout=subprocess.DEVNULL)
        fixture = json.loads((here / "fixture.json").read_text())
        cpus = sorted(os.sched_getaffinity(0))[:2]
        if len(cpus) != 2:
            raise RuntimeError("Two CPUs required")
        server = [sys.executable, "-c", WATCHED] if args.arrival else ["exomem"]
        command = ["taskset", "-c", ",".join(map(str, cpus)), *server, "--transport", "http",
                   "--host", "127.0.0.1", "--port", "8765"]
        print("start", size, store, indices.start, fixture["rows"], "setup_s", round(CLOCK() - prep, 2))
        # An arrival starts the same vault twice: a first start, then an ordinary one, which also takes the conversations.
        for visit in ((0, 1) if args.arrival else (None,)):
            passed = serve(here, env, command, size, store, range(0) if visit == 0 else indices, meter, args,
                           deadline, fixture, visit)
        if args.arrival:
            (here / "sent.json").write_text(json.dumps(fixture["sent"]))
            subprocess.run([sys.executable, "-c", "from cell_latency import count_marks, json, Path, sys; "
                            "count_marks(Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text()), sys.argv[3] == 'store')",
                            str(here / "vault"), str(here / "sent.json"), "store" if store else "file"],
                           cwd=Path(__file__).parent, env=offline, check=False)
        phases(Path(env["EVERMATTER_LOG_DIR"]), f"{size}/{indices.start}")
        return passed


def serve(here, env, command, size, store, indices, meter, args, deadline, fixture, visit):
    path = here / f"output-{visit or 0}.log"
    told = here / f"ready-{visit or 0}.log"
    env = {**env, "CELL_READY_LOG": str(told)}
    try:
        with path.open("w+") as log:
            cold = CLOCK()
            process = subprocess.Popen(command, env=env, cwd=here, stdout=log, stderr=log)
            try:
                passed = asyncio.run(exercise(env, process, fixture, meter, indices, cold, deadline,
                                              args.control and not store and indices.start == 0, visit, told))
                print("end_rss", (read_smaps_rollup(process.pid) or {}).get("rss_bytes"))
                print("peak_bytes", read_peak_rss(process.pid), "affinity", sorted(os.sched_getaffinity(process.pid)))
            except BaseException:
                log.seek(0)
                print(log.read()[-1500:].replace(env["EVERMATTER_CLOUD_CELL_TOKEN"], "[test bearer]"))
                raise
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
            return passed
    finally:
        if visit is not None and told.exists():
            print("ready at the end", visit, told.read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", type=int, nargs="+", default=[50, 500, 4000])
    parser.add_argument("--samples", type=int, default=200)
    parser.add_argument("--mode", choices=["file", "store", "both"], default="file")
    parser.add_argument("--lexical", action="store_true")
    parser.add_argument("--control", action="store_true")
    parser.add_argument("--arrival", action="store_true",
                        help="Start each vault twice, save from the first admitted second, and settle before the samples")
    parser.add_argument("--seconds", type=int, default=4400, help="Stop starting conversations after this long")
    args = parser.parse_args()
    for port in (8765, 8766):
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            check.bind(("127.0.0.1", port))
    # Import the client before starting the cold clock.
    import fastmcp

    print("profile", "lexical" if args.lexical else "bge-m3", fastmcp.__version__,
          sys.version.split()[0], sorted(os.sched_getaffinity(0)))
    deadline = CLOCK() + args.seconds
    passed = True
    reports = {}
    try:
        for size in args.sizes:
            for mode in (["file", "store"] if args.mode == "both" else [args.mode]):
                meter = reports[f"{mode}/{size}"] = Meter()
                # Reset small vaults before the writes change the size class.
                step = min(200, max(20, size // 5))
                if args.arrival:
                    # The second start keeps its process for every sample.
                    passed &= batch(size, mode == "store", range(args.samples), meter, args, deadline)
                    passed &= not args.samples or len(meter.samples) == 9
                    continue
                for start in range(0, args.samples, step):
                    if CLOCK() >= deadline:
                        raise TimeoutError("Sample budget exhausted")
                    indices = range(start, min(args.samples, start + step))
                    passed &= batch(size, mode == "store", indices, meter, args, deadline)
                passed &= len(meter.samples) == 9 and all(len(times) == args.samples for times in meter.samples.values())
    finally:
        print("mode/pages tool n median_ms p95_ms max_ms errors incomplete")
        for label, meter in reports.items():
            meter.report(label)
    if not passed:
        raise SystemExit("Check the control and the sample counts")


if __name__ == "__main__":
    main()

"""Measure one derivation turn per kind of page on an invented vault (diagnosis only, not a test suite member)."""
# ruff: noqa: F811, F401

from __future__ import annotations

import cProfile
import gc
import io
import json
import os
import pstats
import random
import sys
import threading
import time
import uuid
from collections import defaultdict

import pytest
import sqlalchemy
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_managed_collections_migration import coordinator_url
from test_vault_store_graph_readers import host_identity
from test_vault_store_migration import vault
from test_vault_store_served import worker_writes

from evermatter import (
    context_catalogue,
    epistemic_graph,
    find,
    lexstore,
    memory_refs,
    prior_claims,
    runtime_resources,
    semantic_contract,
)
from evermatter import vault as vault_module
from evermatter.governance import page_admission
from evermatter.vault_store import derivation, derive, name_mention_pass, read, rederive, write

stored, writer, served = read_write.stored, read_write.writer, write_path.served

PAGES = int(os.environ.get("DIAG_PAGES", "6000"))
ROUNDS = int(os.environ.get("DIAG_ROUNDS", "3"))
LINKERS = int(os.environ.get("DIAG_LINKERS", "300"))
BUSY = [int(n) for n in os.environ.get("DIAG_BUSY", "1,4").split(",") if n]
TREES = os.environ.get("DIAG_TREES", "1") == "1"
KB = "Knowledge Base"
WORDS = (
    "lantern harbour tide keeper ledger beacon rope ferry signal chart mooring gull current survey anchor "
    "weather crew cargo pilot shoal lens oil wick bell fog channel buoy depth pier watch"
).split()


def prose(rng, size):
    out = []
    length = 0
    while length < size:
        words = [rng.choice(WORDS) for _ in range(rng.randint(8, 16))]
        text = " ".join(words).capitalize() + "."
        out.append(text)
        length += len(text) + 1
    return "\n\n".join(" ".join(out[i:i + 5]) for i in range(0, len(out), 5))


def front(title, kind="insight", extra="", ident=None):
    return (f"---\nexomem_id: {ident or uuid.uuid5(uuid.NAMESPACE_URL, title)}\ntitle: {title}\ntype: {kind}\nstatus: active\n"
            f"created: 2026-01-02\nupdated: 2026-02-03\ntags: [navigation, fieldwork]\n{extra}---\n# {title}\n\n")


def base_rel(i):
    return f"{KB}/Notes/Insights/Survey note {i:05d}.md"


def person_rel(i):
    return f"{KB}/Entities/People/Keeper {i:04d} Marlow.md"


def base_page(i, n, note=""):
    """A page of about 4 KB with 12 links, 6 units and 2 relations."""
    rng = random.Random(i)
    links = [f"[[Survey note {rng.randrange(n):05d}]]" for _ in range(12)]
    units = "".join(
        f"- [finding] The {rng.choice(WORDS)} was seen {k} times near the {rng.choice(WORDS)}. ^f{k}\n" for k in range(6))
    relations = "".join(f"- supports [[{base_rel(rng.randrange(n))[:-3]}]]\n" for _ in range(2))
    hub = "See [[Beacon Hub]].\n\n" if i < LINKERS else ""
    hub += "Asked [[Orla Quayside]] about it.\n\n" if LINKERS <= i < 2 * LINKERS else ""
    hub += f"Seen by Keeper {i % 400:04d} Marlow.\n\n" if i % 5 == 0 else ""
    return (front(f"Survey note {i:05d}") + note + hub + prose(rng, 2600) + "\n\n" + " and ".join(links)
            + f".\n\n## Observations\n\n{units}\n## Relations\n\n{relations}").encode()


def person(i):
    return (front(f"Keeper {i:04d} Marlow", "entity", f"entity_type: person\naliases: [K{i:04d} Marlow]\n")
            + "A keeper of the tide ledger.\n").encode()


HUB, ORLA = f"{KB}/Notes/Insights/Beacon.md", f"{KB}/Entities/People/Orla.md"


def hub_page(title):
    return (front(title, ident=uuid.UUID(int=77)) + "The beacon stands at the pier.\n").encode()


def orla(alias):
    return (front("Orla Quayside", "entity", f"entity_type: person\naliases: [{alias}]\n") + "A pilot.\n").encode()


class Tree:
    """Wall and thread time by call path; a frame's own time is its total less its children's."""

    def __init__(self):
        self.stack, self.rows, self.gc = [], defaultdict(lambda: [0, 0.0, 0.0]), [0, 0.0]
        self.owner = threading.get_ident()
        self.patches = []

    def reset(self):
        self.rows.clear()
        self.gc[:] = [0, 0.0]

    def on_gc(self, phase, info):
        if threading.get_ident() != self.owner:
            return
        if phase == "start":
            self.gc_began = time.monotonic()
        else:
            self.gc[0] += info["generation"] == 2
            self.gc[1] += time.monotonic() - self.gc_began

    def wrap(self, owner, name, label=None):
        real = owner.__dict__[name] if isinstance(owner, type) else getattr(owner, name)
        static = isinstance(real, (classmethod, staticmethod))
        call = real.__get__(None, owner) if static else real
        label = label or name.lstrip("_")

        def timed(*args, **kwargs):
            if threading.get_ident() != self.owner:
                return call(*args, **kwargs)
            tag = label(args, kwargs) if callable(label) else label
            self.stack.append(tag)
            key = tuple(self.stack)
            wall, cpu = time.monotonic(), time.thread_time()
            try:
                return call(*args, **kwargs)
            finally:
                row = self.rows[key]
                row[0] += 1
                row[1] += time.monotonic() - wall
                row[2] += time.thread_time() - cpu
                self.stack.pop()

        self.patches.append((owner, name, real))
        setattr(owner, name, staticmethod(timed) if static else timed)

    def snapshot(self):
        return {key: tuple(value) for key, value in self.rows.items()}, tuple(self.gc)


def instrument():
    tree = Tree()
    d = derive._Derivation
    for owner, name, label in (
        (derivation, "_next_batch", None), (derivation, "_advance", None), (derivation, "_advance_caches", None),
        (derivation, "_fold_skills", None), (derivation, "_stored", None),
        (rederive, "adopt_change_journal", None),
        (derive, "derive_paths", None), (derive, "resume_dependencies", None), (derive, "resume_name_mentions", None),
        (d, "__init__", "init"), (d, "_write_lexical_and_identity", None), (d, "_write_inbound", None),
        (d, "_resolver_entries", None), (d, "_entity_names", None), (d, "_dependents", "find_dependents"),
        (d, "_name_mention_dependents", None), (d, "_write_lineage", None), (d, "_write_scope_sets", None),
        (d, "_continuation_inputs", None), (d, "_graph_page", None),
        (d, "_write_graph_batch", lambda a, k: "graph_dependents" if k.get("require_live") else "graph_own"),
        (derive._FragmentLanding, "prime", None),
        (derive, "prepare_lexical_page", None),
        (lexstore, "write_page_rows", None), (lexstore, "delete_page_rows", None),
        (epistemic_graph, "page_graph_rows", None), (epistemic_graph, "write_page_graph_rows", None),
        (epistemic_graph, "graph_registry_stamps", None),
        (prior_claims, "from_connection", "prior_claims"),
        (vault_module.WikilinkResolver, "fork", "resolver_fork"),
        (vault_module.WikilinkResolver, "from_entries", "resolver_build"),
        (read, "vault_triple", None), (page_admission, "replace_row", "admission_row"),
        (find, "_advance_recall_resolver", None),
        (semantic_contract, "advance_corpus_to_audit_point", "advance_corpus"),
        (semantic_contract, "_reconcile_markdown_delta", None),
        (semantic_contract, "_patch_markdown_census", None),
        (name_mention_pass, "advance", "name_walk_find"),
        (sqlalchemy.engine.Connection, "commit", "sql_commit"),
        (sqlalchemy.engine.Connection, "begin", "sql_begin"),
    ):
        tree.wrap(owner, name, label)
    return tree


def commit_undrained(writer, monkeypatch, **change):
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "drain", lambda *_a, **_k: derivation.Drained())
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "diagnosis", **change))


def waiting(writer):
    conn = writer.connection
    return conn.execute("SELECT 1 FROM store_derivation_queue LIMIT 1").fetchone() is not None or bool(
        name_mention_pass.due_keys(conn, derivation._stamp(derivation._now())))


class Bench:
    def __init__(self, root, writer, monkeypatch):
        self.root, self.writer, self.patch = root, writer, monkeypatch
        self.tree = instrument()
        gc.callbacks.append(self.tree.on_gc)
        self.batches = []
        for name in ("_derive_measured", "_walk_name_mentions"):
            self.record(name)

    def record(self, name):
        real, tree = getattr(derivation, name), self.tree

        def measured(*args, **kwargs):
            tree.reset()
            wall, cpu = time.monotonic(), time.thread_time()
            began = args[4] if name == "_derive_measured" else wall
            out = real(*args, **kwargs)
            ended = time.monotonic()
            if name == "_derive_measured" or out:
                rows, collected = tree.snapshot()
                self.batches.append({
                    "what": name, "pages": len(args[2]) if name == "_derive_measured" else 0,
                    "wall": ended - wall, "select": wall - began, "cpu": time.thread_time() - cpu,
                    "rows": rows, "gc": collected,
                })
            return out

        self.patch.setattr(derivation, name, measured)

    def drain(self):
        """Every turn of the store thread until nothing waits: the batches, and the wall time of each turn."""
        self.batches.clear()
        turns = []
        while waiting(self.writer):
            began = time.monotonic()
            derivation.drain(self.root, self.writer, deadline=began + derivation.SLICE_SECONDS)
            turns.append(time.monotonic() - began)
            assert len(turns) < 2000
        return list(self.batches), turns

    def once(self, change, *, count=False):
        commit_undrained(self.writer, self.patch, **change)
        seen = [0]
        if count:
            def traced(_statement):
                seen[0] += 1
            self.writer.connection.set_trace_callback(traced)
        try:
            batches, turns = self.drain()
        finally:
            if count:
                self.writer.connection.set_trace_callback(None)
        return batches, turns, seen[0]

    def kind(self, name, changes, *, show=True, prefix=""):
        runs = []
        for change in changes[:-1]:
            batches, turns, _ = self.once(change)
            runs.append((batches, turns))
        _, _, statements = self.once(changes[-1], count=True)
        biggest = sorted((max(b, key=lambda x: x["wall"]) for b, _ in runs), key=lambda x: x["wall"])
        middle = biggest[len(biggest) // 2]
        print(f"K {prefix}{name}|b{len(runs[0][0])} t{len(runs[0][1])}"
              f"|sum {sum(b['wall'] for b in runs[0][0]):.2f}/{sum(b['cpu'] for b in runs[0][0]):.2f}"
              f"|max " + " ".join(f"{b['wall']:.3f}/{b['cpu']:.3f}" for b in biggest)
              + f"|p{middle['pages']}|turn {max(max(t) for _, t in runs):.2f}|sql {statements}"
              f"|gc {middle['gc'][0]},{middle['gc'][1]:.3f}|{self.resident()}", flush=True)
        if show:
            self.show(middle)
        return middle

    def resident(self):
        held = semantic_contract.borrow_published_corpus(self.root)
        return "resident" if held is not None else "gone"

    def show(self, batch, share=0.04):
        """One line a call path: its depth, name, calls, wall, thread time and own wall, in ms."""
        total = batch["wall"]
        rows = batch["rows"]
        for key in sorted(rows):
            calls, wall, cpu = rows[key]
            if not TREES or wall < max(share * total, 0.0015):
                continue
            inner = sum(rows[k][1] for k in rows if len(k) == len(key) + 1 and k[:len(key)] == key)
            print(f"{'.' * len(key)}{key[-1]} {calls} {wall * 1000:.0f} {cpu * 1000:.0f} {(wall - inner) * 1000:.0f}")
        top = sum(value[1] for key, value in rows.items() if len(key) == 1)
        print(f".rest {(total - top) * 1000:.0f}", flush=True)

    def profile(self, name, change, lines=16):
        if not TREES:
            return
        commit_undrained(self.writer, self.patch, **change)
        profiler = cProfile.Profile()
        profiler.enable()
        self.drain()
        profiler.disable()
        out = io.StringIO()
        pstats.Stats(profiler, stream=out).strip_dirs().sort_stats("tottime").print_stats(lines)
        print(f"P {name}")
        for line in out.getvalue().splitlines()[7:]:
            if parts := line.split(None, 5):
                print(" ".join((parts[0], parts[1], parts[3], parts[-1][:70])) if len(parts) == 6 else line[:80])
        sys.stdout.flush()


class Busy:
    def __init__(self, threads):
        self.stop = False
        self.threads = [threading.Thread(target=self.spin, daemon=True) for _ in range(threads)]

    def spin(self):
        value = 0
        while not self.stop:
            for step in range(2000):
                value = (value * 31 + step) & 0xFFFF

    def __enter__(self):
        for thread in self.threads:
            thread.start()

    def __exit__(self, *_):
        self.stop = True
        for thread in self.threads:
            thread.join()


def put(rel, body):
    return {"puts": (write.PagePut(rel, body.encode() if isinstance(body, str) else body),)}


def long_page(size, tick):
    rng = random.Random(size)
    return front(f"Long page {size}") + f"Tick {tick}.\n\n" + prose(rng, size)


def link_page(links, tick):
    text = "\n".join(f"The crew read [[Survey note {(k * 7) % PAGES:05d}]] on day {k}." for k in range(links))
    return front(f"Link page {links}") + f"Tick {tick}.\n\n{text}\n"


def unit_page(units, tick):
    text = "".join(f"- [finding] The {WORDS[k % len(WORDS)]} moved {k} fathoms at dawn. ^u{k}\n" for k in range(units))
    return front(f"Unit page {units}") + f"Tick {tick}.\n\n## Observations\n\n{text}"


def log_page(size, tick):
    text = "# Log\n\n---\n"
    entries, length, k = [], 0, 0
    while length < size:
        entry = (f"\n## [2026-02-{k % 28 + 1:02d}] edit | Notes/Insights/Survey note {k % PAGES:05d}\n\n"
                 f"> The {WORDS[k % len(WORDS)]} entry was corrected after the survey, tick {k}.\n\n"
                 "```exomem-operation-v1\n" + json.dumps({"after_hash": "a" * 64, "before_hash": "b" * 64, "version": 1, "n": k})
                 + "\n```\n")
        entries.append(entry)
        length += len(entry)
        k += 1
    return text + f"\n## [2026-03-01] edit | Notes/Insights/Tick {tick}\n\n> Tick.\n" + "".join(entries)


def dense_rel(i):
    return f"{KB}/Notes/Insights/Dense note {i:04d}.md"


def dense_page(i):
    """A linker with 40 units and 40 links, about 9 KB."""
    rng = random.Random(f"dense {i}")
    units = "".join(f"- [finding] The {rng.choice(WORDS)} moved {k} fathoms by [[Survey note {rng.randrange(PAGES):05d}]]. ^d{k}\n"
                    for k in range(40))
    return (front(f"Dense note {i:04d}") + "See [[Pier Hub]].\n\n" + prose(rng, 3000) + f"\n\n## Observations\n\n{units}").encode()


def skill_page(tick):
    return (f"---\nname: tide-check\ndescription: Use when a passage depends on the harbour tide, tick {tick}.\n---\n"
            "# Tide check\n\n1. Read the harbour tide table before you sail.\n")


@pytest.fixture
def grown(served, writer, monkeypatch):
    for name in ("EVERMATTER_DISABLE_CORPUS_CACHE", "EVERMATTER_DISABLE_RESOLVER_WARM"):
        monkeypatch.delenv(name, raising=False)
    worker_writes(monkeypatch)
    print("HOST", json.dumps(host_identity()), "python", sys.version.split()[0],
          "switch interval", runtime_resources.configure_gil_switch_interval(), flush=True)
    began = time.monotonic()
    puts = [write.PagePut(HUB, hub_page("Beacon Hub")), write.PagePut(ORLA, orla("Orla Q"))]
    puts += [write.PagePut(person_rel(i), person(i)) for i in range(400)]
    puts += [write.PagePut(base_rel(i), base_page(i, PAGES)) for i in range(PAGES)]
    for start in range(0, len(puts), 200):
        commit_undrained(writer, monkeypatch, puts=tuple(puts[start:start + 200]))
    while waiting(writer):
        derivation.drain(served.resolve(), writer)
    print(f"BUILT {len(puts)} pages in {time.monotonic() - began:.0f} s", flush=True)
    began = time.monotonic()
    semantic_contract.build_corpus_context(served)
    find.shared_resolver(served)
    print(f"WARMED corpus and resolver in {time.monotonic() - began:.1f} s; recall resolvers {len(find._RECALL_RESOLVER_CACHE)}",
          flush=True)
    gc.collect()
    gc.freeze()
    yield served.resolve()
    gc.unfreeze()


@pytest.mark.timeout(0)
def test_turns(grown, writer, monkeypatch):
    bench = Bench(grown, writer, monkeypatch)
    n = PAGES
    ticks = range(ROUNDS + 1)
    print("PROJECTIONS graph_dependency_pass", bool(writer.connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name='graph_dependency_pass'").fetchone()), flush=True)
    plain = f"{KB}/Notes/Insights/Plain.md"
    bench.once(put(plain, front("Plain") + "The tide rose.\n"))
    bench.kind("short edit, no links", [put(plain, front("Plain") + f"The tide rose {t} times.\n") for t in ticks])
    bench.kind("edit of an ordinary page", [put(base_rel(n - 5), base_page(n - 5, n, f"Tick {t}.\n\n")) for t in ticks])
    bench.kind("new page, no links to it", [put(f"{KB}/Notes/Insights/Fresh {t}.md", front(f"Fresh {t}") + "A new tide.\n") for t in ticks])
    bench.kind("new Entity", [put(f"{KB}/Entities/People/Newcomer {t}.md", person(9000 + t)) for t in ticks])
    titles = ["Beacon Mark", "Beacon Hub", "Beacon Mark", "Beacon Hub", "Beacon Mark", "Beacon Hub"]
    hub_changes = lambda: [put(HUB, hub_page(titles[t])) for t in ticks]  # noqa: E731
    bench.kind(f"title change, {LINKERS} linkers", hub_changes())
    aliases = lambda: [put(ORLA, orla(f"Orla Quay {t}")) for t in ticks]  # noqa: E731
    bench.kind(f"Entity alias change, {LINKERS} linkers", aliases())
    for links in (50, 200):
        rel = f"{KB}/Notes/Insights/Link page {links}.md"
        bench.once(put(rel, link_page(links, "seed")))
        bench.kind(f"page with {links} links", [put(rel, link_page(links, t)) for t in ticks])
    for size in (50_000, 200_000):
        rel = f"{KB}/Notes/Insights/Long page {size}.md"
        bench.once(put(rel, long_page(size, "seed")))
        bench.kind(f"prose page of {size} bytes", [put(rel, long_page(size, t)) for t in ticks])
    for units in (100, 400, 1000):
        rel = f"{KB}/Notes/Insights/Unit page {units}.md"
        bench.once(put(rel, unit_page(units, "seed")))
        bench.kind(f"page with {units} units", [put(rel, unit_page(units, t)) for t in ticks])
    log = f"{KB}/log.md"
    bench.once(put(log, log_page(120_000, "seed")))
    bench.kind("change log of 120 KB", [put(log, log_page(120_000, t)) for t in ticks])
    context_catalogue._fold_all(grown, "diagnosis", "diagnosis")
    skill = f"{KB}/Skills/tide-check/SKILL.md"
    bench.once(put(skill, skill_page("seed")))
    bench.kind("skill page", [put(skill, skill_page(t)) for t in ticks])
    bench.kind("deleted page", [{"deletes": (write.PageDelete(base_rel(n - 50 - t)),)} for t in ticks])

    pier = f"{KB}/Notes/Insights/Pier.md"
    pier_titles = ["Pier Mark", "Pier Hub"] * 8
    pier_changes = [put(pier, hub_page(title).replace(b"-00000000004d", b"-00000000004e")) for title in pier_titles]
    bench.once(pier_changes[1])
    for start in range(0, LINKERS, 100):
        bench.once({"puts": tuple(write.PagePut(dense_rel(i), dense_page(i)) for i in range(start, min(LINKERS, start + 100)))})
    bench.kind(f"title change, {LINKERS} linkers of 40 units and 40 links", pier_changes[:ROUNDS + 1])
    for limit in (8, 2, 1):
        with monkeypatch.context() as patch:
            patch.setattr(derivation, "BATCH_PAGES", limit)
            bench.kind(f"the same with BATCH_PAGES {limit}", pier_changes[:ROUNDS + 1], show=limit == 1)

    # Vault-wide rows that a folder move leaves: one prior path for each page.
    with writer.handle.transaction(collection_free=True) as tx:
        tx.executemany(
            "INSERT OR IGNORE INTO prior_paths(prior_path, path, prior_stem) VALUES (?, ?, ?)",
            [(f"{KB}/Former/Survey note {i:05d}.md", base_rel(i), f"survey note {i:05d}") for i in range(n)],
        )
    bench.kind("short edit, no links, every page moved once",
               [put(plain, front("Plain") + f"The tide fell {t} times.\n") for t in ticks])

    slow = {
        "short edit, every page moved once": lambda tag: [
            put(plain, front("Plain") + f"The tide {tag} {t} times.\n") for t in ticks],
        f"title change, {LINKERS} linkers": lambda tag: hub_changes(),
        f"title change, {LINKERS} dense linkers": lambda tag: pier_changes[:ROUNDS + 1],
        "page with 1000 units": lambda tag: [
            put(f"{KB}/Notes/Insights/Unit page 1000.md", unit_page(1000, f"{tag}{t}")) for t in ticks],
        "change log of 120 KB": lambda tag: [put(log, log_page(120_000, f"{tag}{t}")) for t in ticks],
        "prose page of 200000 bytes": lambda tag: [
            put(f"{KB}/Notes/Insights/Long page 200000.md", long_page(200_000, f"{tag}{t}")) for t in ticks],
    }
    for threads in BUSY:
        for name, changes in slow.items():
            with Busy(threads):
                bench.kind(name, changes(f"b{threads}"), prefix=f"[{threads} busy] ", show=threads == 1)
    bench.profile("title change", pier_changes[0])
    bench.profile("short edit", put(plain, front("Plain") + "The tide turned.\n"))
    bench.profile("page with 1000 units", put(f"{KB}/Notes/Insights/Unit page 1000.md", unit_page(1000, "profile")))
    bench.profile("change log", put(log, log_page(120_000, "profile")))

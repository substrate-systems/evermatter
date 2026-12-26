"""Measure what a save does on the store thread right after a relation-registry change (diagnosis only)."""
# ruff: noqa: F811, F401

from __future__ import annotations

import cProfile
import dataclasses
import gc
import io
import json
import logging
import os
import pstats
import re
import sys
import threading
import time
from collections import defaultdict

import pytest
import test_vault_store_read_write as read_write
from diag_store_turns import (
    KB,
    PAGES,
    Busy,
    base_page,
    base_rel,
    front,
    person,
    person_rel,
)
from test_managed_collections_migration import coordinator_url
from test_vault_store_graph_readers import host_identity
from test_vault_store_migration import vault
from test_vault_store_served import call, commit, derived, store_rows, store_thread, worker_writes

from evermatter import (
    edit,
    find,
    foreground_priority,
    indexes,
    relation_registry,
    runtime_resources,
    semantic_contract,
    semantic_writes,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import runtime
from evermatter.vault_store import derive, projector, rederive, write

stored = read_write.stored
PLAIN = f"{KB}/Notes/Insights/Plain.md"
LIMIT = float(os.environ.get("DIAG_LIMIT", "120"))
UNTIL = float(os.environ.get("DIAG_UNTIL", "900"))
STARTED = time.monotonic()


class Trees:
    """Wall and thread time by thread and call path."""

    def __init__(self):
        self.local, self.rows, self.lock = threading.local(), defaultdict(lambda: [0, 0.0, 0.0]), threading.Lock()
        self.events = []

    def wrap(self, owner, name, label=None, event=False):
        real = getattr(owner, name)
        label = label or name.lstrip("_")

        def timed(*args, **kwargs):
            stack = self.local.__dict__.setdefault("stack", [])
            stack.append(label)
            key = (threading.current_thread().name, *stack)
            wall, cpu = time.monotonic(), time.thread_time()
            result = "raised"
            try:
                out = real(*args, **kwargs)
                result = "none" if out is None else str(out) if isinstance(out, (bool, str)) else "ok"
                return out
            finally:
                ended = time.monotonic()
                spent = time.thread_time() - cpu
                stack.pop()
                with self.lock:
                    row = self.rows[key]
                    row[0] += 1
                    row[1] += ended - wall
                    row[2] += spent
                    if event:
                        self.events.append((label, wall, ended, spent, result))

        setattr(owner, name, timed)

    def reset(self):
        with self.lock:
            self.rows.clear()

    def show(self, thread, least=0.02):
        with self.lock:
            rows = {key[1:]: tuple(value) for key, value in self.rows.items() if key[0] == thread}
        for key in sorted(rows):
            calls, wall, cpu = rows[key]
            if wall >= least:
                print(f"{'.' * len(key)}{key[-1]} {calls} {wall:.2f}/{cpu:.2f}")


class Lines(logging.Handler):
    """The corpus's own log lines, with the thread and the time, as a live log has them."""

    def __init__(self, thread):
        super().__init__(logging.INFO)
        self.thread, self.rows = thread, []

    def emit(self, record):
        text = record.getMessage()
        if text.startswith(("semantic corpus", "semantic store corpus", "store corpus", "background rebuild")):
            where = "store" if threading.current_thread().name == self.thread else threading.current_thread().name[-12:]
            self.rows.append((time.monotonic(), where, text.replace("semantic corpus ", "")))


def instrument():
    trees = Trees()
    for owner, name, label, event in (
        (writer_lease.LeaseManager, "_run_store_attempt", "ATTEMPT", True),
        (edit, "edit", "edit", False), (edit, "commit_edit", None, False),
        (find, "_writer_resolver_snapshot", "resolver_snapshot", False),
        (vault_module.WikilinkResolver, "_build", "READ_EVERY_PAGE", True),
        (indexes, "compute_subindex_writes", None, False),
        (semantic_writes, "preflight_existing", None, False),
        (semantic_contract, "_disk_page_census", "disk_walk", False),
        (semantic_contract, "advance_corpus_to_audit_point", "advance", False),
        (semantic_contract, "_store_resident_entry", None, False),
        (semantic_contract, "_store_corpus_warming", "refuse_warming", False),
        (semantic_contract, "build_corpus_context_with_census", "corpus_and_enrichment", False),
        (semantic_contract, "_build_corpus_context_with_census", "corpus_lookup", False),
        (semantic_contract, "_reparse_page_document", "parse_page_again", False),
        (semantic_contract, "_derive_relation_facts", None, False),
        (semantic_contract, "warm_writer_enrichment", None, True),
        (semantic_contract, "collect_store_corpus", "BUILD", True),
        (derive, "derive_paths", None, False), (rederive, "settle", "registry_pass", True),
    ):
        trees.wrap(owner, name, label, event)
    return trees


class Bench:
    def __init__(self, root, trees):
        self.root, self.trees, self.count, self.relations = root, trees, 0, 0
        self.thread = runtime._server(root).thread.name
        self.lines = Lines(self.thread)
        logger = logging.getLogger("evermatter")
        logger.addHandler(self.lines)
        logger.setLevel(logging.INFO)

    def resident(self):
        root = self.root
        return semantic_contract._store_resident_entry(
            root, semantic_contract._corpus_cache_key(root), relation_registry.core_registry(),
            semantic_contract.semantic_language_registry.core_registry())

    def settled(self, seconds=LIMIT):
        """Wait until the registry pass has ended and the corpus is current; the time it took, or None."""
        began, reflected_at, asked = time.monotonic(), None, False
        while time.monotonic() - began < seconds:
            meta = dict(store_rows(self.root, "SELECT key, value FROM store_meta WHERE key IN (?, ?)",
                                   rederive.OVERLAY_REVISION, rederive.REGISTRY_REVISION))
            reflected = int(meta.get(rederive.REGISTRY_REVISION) or 0) >= int(meta.get(rederive.OVERLAY_REVISION) or 0)
            if reflected and self.resident() is not None:
                return time.monotonic() - began
            if reflected and reflected_at is None:
                reflected_at = time.monotonic()
            if reflected_at is not None and not asked and time.monotonic() - reflected_at > 3:
                # Nobody asks for a build after the pass's own end, so the next save meets a stale corpus.
                asked = True
                print(f"E corpus stale {time.monotonic() - reflected_at:.1f} s after the registry pass ended, and nobody rebuilds it", flush=True)
                runtime.request_corpus_warm(self.root)
            time.sleep(0.25)
        return None

    def pass_ended(self, seconds=LIMIT):
        began = time.monotonic()
        while time.monotonic() - began < seconds:
            meta = dict(store_rows(self.root, "SELECT key, value FROM store_meta WHERE key IN (?, ?)",
                                   rederive.OVERLAY_REVISION, rederive.REGISTRY_REVISION))
            if int(meta.get(rederive.REGISTRY_REVISION) or 0) >= int(meta.get(rederive.OVERLAY_REVISION) or 0):
                return True
            time.sleep(0.05)
        return False

    def delta(self):
        self.relations += 1
        call(self.root, "schema_memory", operation="save-relations", subject="relations", why="A relation the crew uses.",
             expected_hash=relation_registry.load_registry(self.root).extension_hash,
             proposal={"upsert": {f"harbour.steers_{self.relations}": {
                 "parent": "relates_to", "description": f"Steers the crew, kind {self.relations}."}}})

    def edit(self):
        old = f"The tide rose {self.count} times."
        call(self.root, "edit_memory", path=PLAIN, why="A new reading.", operation={
            "kind": "replace_string", "old_string": old, "new_string": f"The tide rose {self.count + 1} times."})
        self.count += 1

    def remember(self):
        self.count_notes = getattr(self, "count_notes", 0) + 1
        name = f"Pilot reading {self.count_notes}"
        call(self.root, "remember", title=name, status="draft", summary=f"{name} is present.",
             content=f"## Observations\n\n- [finding] {name} stands on its own.\n")

    def observe(self):
        self.count_seen = getattr(self, "count_seen", 0) + 1
        call(self.root, "observe_memory", path=PLAIN, category="finding", content=f"The lens turned {self.count_seen} times.")

    def attempts(self, name, save, *, zero=None, tries=60, trees=2):
        """Repeat one save until it lands, as the queue does; one line for each attempt."""
        zero = zero or time.monotonic()
        for number in range(1, tries + 1):
            self.trees.reset()
            began, code = time.monotonic(), "SAVED"
            try:
                save()
            except OpError as error:
                code = error.code
            except Exception as error:  # noqa: BLE001 - the scene ends, the others still run
                code = f"FAILED {type(error).__name__} {error}"[:160]
            ended = time.monotonic()
            print(f"A {name}|{number}|at {began - zero:.1f}|{ended - began:.2f} s|{code}", flush=True)
            if number <= trees or code == "SAVED":
                self.trees.show(self.thread, least=max(0.01, 0.02 * (ended - began)))
            if code == "SAVED" or code.startswith("FAILED") or ended - zero > LIMIT:
                return
            time.sleep(0.75)

    def timeline(self, zero):
        """Each whole read of the vault and the pass since `zero`: start, end, thread time and result."""
        shown = {}
        for at, where, text in self.lines.rows:
            if at >= zero - 0.05:
                key = (where, re.sub(r"[\d.]+", "#", text))
                shown.setdefault(key, []).append((at - zero, text))
        for (where, _), rows in list(shown.items())[:12]:
            print(f"L x{len(rows)} {where} at {' '.join(f'{at:.1f}' for at, _ in rows[:6])}|{rows[-1][1][:230]}")
        self.lines.rows.clear()
        for label in ("BUILD", "READ_EVERY_PAGE", "warm_writer_enrichment"):
            rows = [e for e in self.trees.events if e[0] == label and e[1] >= zero - 0.05]
            print(f"E {label} x{len(rows)} " + " ".join(
                f"[{b - zero:.1f}-{e - zero:.1f} cpu {c:.1f} {r}]" for _l, b, e, c, r in rows[:14]), flush=True)
        turns = [e for e in self.trees.events if e[0] == "registry_pass" and e[1] >= zero - 0.05 and e[2] - e[1] > 0.02]
        if turns:
            print(f"E registry_pass turns {len(turns)} from {turns[0][1] - zero:.1f} to {turns[-1][2] - zero:.1f} "
                  f"wall {sum(e[2] - e[1] for e in turns):.1f} cpu {sum(e[3] for e in turns):.1f}")
        held = [e for e in self.trees.events if e[0] == "ATTEMPT" and e[1] >= zero - 0.05]
        print(f"E store thread held by saves {sum(e[2] - e[1] for e in held):.1f} s, cpu {sum(e[3] for e in held):.1f}", flush=True)

    def scene(self, name, save=None, *, busy=0, wait=False, again=False):
        assert self.settled() is not None, "the vault did not settle before the scene"
        print(f"S {name}", flush=True)
        self.trees.events.clear()
        with Busy(busy):
            zero = time.monotonic()
            self.delta()
            print(f"A delta|{time.monotonic() - zero:.2f} s")
            if wait:
                print(f"A corpus and rows current after {self.settled()}", flush=True)
                assert find.await_recall_resolver_warm(300)
            if save is not None:
                self.attempts(name, save, zero=zero)
            landed = time.monotonic() - zero
            if again and self.pass_ended():
                print(f"A registry pass ended at {time.monotonic() - zero:.1f}; the same save again", flush=True)
                self.attempts(name + ", after the pass", save, zero=zero)
            whole = self.settled()
            print(f"E saves ended {landed:.1f}; corpus and rows current at "
                  f"{'never' if whole is None else round(time.monotonic() - zero, 1)}")
        self.timeline(zero)


@pytest.mark.timeout(0)
def test_saves(stored, monkeypatch):
    for name in ("EVERMATTER_DISABLE_CORPUS_CACHE", "EVERMATTER_DISABLE_RESOLVER_WARM"):
        monkeypatch.delenv(name, raising=False)
    worker_writes(monkeypatch)
    root = stored.resolve()
    print("HOST", json.dumps(host_identity()), "switch interval", runtime_resources.configure_gil_switch_interval(), flush=True)
    stop = threading.Event()
    with store_thread(root, startup_seconds=300):
        began = time.monotonic()
        puts = [write.PagePut(PLAIN, (
            front("Plain") + "The tide rose 0 times.\n\n## Observations\n\n- [finding] The lens was clean.\n\n"
            f"## Relations\n\n- supports [[{base_rel(1)[:-3]}]]\n").encode())]
        puts += [write.PagePut(person_rel(i), person(i)) for i in range(min(400, PAGES))]
        puts += [write.PagePut(base_rel(i), base_page(i, PAGES)) for i in range(PAGES)]
        for start in range(0, len(puts), 100):
            commit(root, puts=tuple(puts[start:start + 100]))
        derived(root, seconds=5400)
        print(f"BUILT {len(puts)} pages in {time.monotonic() - began:.0f} s", flush=True)

        def project():
            while not stop.wait(0.3):
                try:
                    projector.Projector(root).run_pass()
                except Exception as error:  # noqa: BLE001 - the next pass tries again
                    errors.append(f"{type(error).__name__}: {error}"[:200])

        errors = []
        thread = threading.Thread(target=project, name="diag-projector", daemon=True)
        thread.start()
        began = time.monotonic()
        while store_rows(root, "SELECT 1 FROM store_projection_queue LIMIT 1") and time.monotonic() - began < 1800:
            time.sleep(0.5)
        print(f"PROJECTED in {time.monotonic() - began:.0f} s, files {sum(1 for _ in root.rglob('*.md'))}, "
              f"errors {len(errors)} {errors[:1]}", flush=True)
        try:
            run_scenes(root, monkeypatch)
        finally:
            stop.set()
            thread.join(60)
            print(f"PROJECTOR errors {len(errors)} {errors[-1:]}", flush=True)


def run_scenes(root, monkeypatch):
    assert find.await_recall_resolver_warm() is not None
    began = time.monotonic()
    trees = instrument()
    bench = Bench(root, trees)
    runtime.request_corpus_warm(root)
    print(f"WARMED {bench.settled(1800)}", flush=True)
    gc.collect()

    began, cpu = time.monotonic(), time.thread_time()
    vault_module.WikilinkResolver(root)
    print(f"DIRECT every-page resolver build, nothing else running: {time.monotonic() - began:.2f}/{time.thread_time() - cpu:.2f}")
    profiler = cProfile.Profile()
    profiler.runcall(vault_module.WikilinkResolver, root)
    out = io.StringIO()
    pstats.Stats(profiler, stream=out).strip_dirs().sort_stats("cumtime").print_stats(22)
    for line in out.getvalue().splitlines()[7:]:
        parts = line.split(None, 5)
        if len(parts) == 6:
            print("P", parts[0], parts[1], parts[3], parts[-1][:60])

    print("S warm corpus, no registry change", flush=True)
    trees.events.clear()
    for name, save in (("edit", bench.edit), ("edit", bench.edit), ("remember", bench.remember), ("observe", bench.observe)):
        bench.attempts(name, save, tries=20, trees=1)
        bench.settled()

    def left():
        spent = time.monotonic() - STARTED
        print(f"S --- {spent:.0f} s since the start", flush=True)
        return spent < UNTIL

    before = bench.resident()
    bench.scene("edit", bench.edit, again=True)
    assert bench.settled() is not None
    compare(before, bench.resident())
    for key, memo in semantic_contract._ENRICHED_CONTEXT_MEMO.items():
        other = sum(1 for path, state in memo[3].items() if state.document is not memo[0].pages[path].document)
        print(f"X enrichment memo supplied={key[1]} pages {len(memo[3])}, whose parse the added relations changed {other}", flush=True)

    # The cost that stays when the save comes after the corpus is current, and where it can go instead.
    if left():
        bench.scene("edit after the corpus is current", bench.edit, wait=True)
    publish = semantic_contract.publish_store_corpus

    def publish_then_enrich(vault_root):
        done = publish(vault_root)
        if done:
            semantic_contract.warm_writer_enrichment(vault_root)
        return done

    if left():
        with monkeypatch.context() as patch:
            patch.setattr(semantic_contract, "publish_store_corpus", publish_then_enrich)
            bench.scene("edit after the builder also enriched", bench.edit, wait=True)

    build = vault_module.WikilinkResolver._build

    def no_build_on_store_thread(self):
        if runtime.on_store_thread(root):
            raise semantic_contract._store_corpus_warming(root)
        return build(self)

    if left():
        with monkeypatch.context() as patch:
            patch.setattr(vault_module.WikilinkResolver, "_build", no_build_on_store_thread)
            bench.scene("edit, whole read refused on the store thread", bench.edit)

    entries = semantic_contract._configuration_entries

    def without_registry_revisions(*args):
        found = entries(*args)
        return None if found is None else tuple(e for e in found if e[0] not in (
            f"<store:{rederive.OVERLAY_REVISION}>", f"<store:{rederive.REGISTRY_REVISION}>"))

    if left():
        with monkeypatch.context() as patch:
            patch.setattr(semantic_contract, "_configuration_entries", without_registry_revisions)
            runtime.request_corpus_warm(root)
            bench.scene("edit, corpus key without the two registry revisions", bench.edit)
        runtime.request_corpus_warm(root)
    if left():
        bench.scene("registry change, no save")
    if left():
        bench.scene("edit, 4 busy threads", bench.edit, busy=4)
    if left():
        with monkeypatch.context() as patch:
            patch.setenv(foreground_priority.WAIT_SHARE_ENV, "0")
            bench.scene("edit, builder never waits", bench.edit)
    if left():
        bench.scene("remember", bench.remember)
    if left():
        bench.scene("observe", bench.observe)
    if left():
        bench.scene("edit, 1 busy thread", bench.edit, busy=1)
    left()


def compare(before, after):
    fields = [f.name for f in dataclasses.fields(before[1])
              if f.compare and getattr(before[1], f.name) != getattr(after[1], f.name)]
    if "pages" in fields:
        old, new = before[1].pages, after[1].pages
        parts = defaultdict(int)
        for path in set(old) | set(new):
            one, two = old.get(path), new.get(path)
            if one != two:
                parts["one side only" if one is None or two is None else ",".join(
                    f.name for f in dataclasses.fields(one) if f.compare and getattr(one, f.name) != getattr(two, f.name))] += 1
        print("X structural pages that differ", dict(parts))
    moved = sorted({item[0] for item in set(before[0]) ^ set(after[0])})
    print(f"X structural corpus rebuilt {before[1] is not after[1]}, fields that differ {fields}, "
          f"census entries that differ {len(moved)} {moved[:6]}", flush=True)

"""Measure what a governed record save does while it holds the vault boundary: elapsed time, CPU and frames."""
from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from collections import Counter

import pytest
import test_served_write_load as drill
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from evermatter import mutation_lock

OUT = os.environ.get("HUB_OUT", "/tmp/hub.txt")
PAGES, LINKS = int(os.environ.get("HUB_PAGES", "300")), int(os.environ.get("HUB_LINKS", "150"))
STOP = int(os.environ.get("HUB_STOP", "100"))
BEGAN = time.monotonic()


def say(text):
    with open(OUT, "a") as out:
        out.write(f"{time.monotonic() - BEGAN:8.2f} {text}\n")


def spread(name, values):
    ranked = sorted(values)
    if not ranked:
        return
    at = lambda share: ranked[min(len(ranked) - 1, max(0, -(-len(ranked) * share // 100) - 1))]  # noqa: E731
    say(f"HOLD {name:22s} n {len(ranked):3d} p50 {at(50):6.1f} p95 {at(95):6.1f} p99 {at(99):6.1f} max {ranked[-1]:6.1f}")


@pytest.mark.timeout(5400)
def test_boundary_hold(stored, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_METRICS", raising=False)
    drill.prepare_seed(stored, PAGES, LINKS, 5)
    say(f"seeded pages {PAGES} links {LINKS}")
    if os.environ.get("HUB_SWITCH_MS"):
        interval = sys.getswitchinterval()
        sys.setswitchinterval(float(os.environ["HUB_SWITCH_MS"]) / 1000)
    lock_class = mutation_lock.VaultMutationCoordinator
    feed, entered = lock_class._feed_hold_bar, lock_class._hold
    states, clocks, samples = {}, {}, []
    held, cpu, faults = [], [], []
    done = threading.Event()

    def report():
        say(f"HOLDALL {[(round(took), round(used)) for took, used in zip(held, cpu)]}")
        spread("all elapsed", held)
        spread("all cpu", cpu)
        for which in ("adding", "dropping"):
            spread(f"{which} elapsed", [took for took, kind in zip(held, kinds) if kind == which])
            spread(f"{which} cpu", [took for took, kind in zip(cpu, kinds) if kind == which])
        spread("switches", faults)
        spread("cpu of a read", [after - before for before, after in zip(reads, reads[1:])])
        if os.environ.get("HUB_PROFILE"):
            import io
            import pstats

            text = io.StringIO()
            stats = pstats.Stats(profiler, stream=text)
            stats.sort_stats("cumulative").print_stats(90)
            stats.sort_stats("tottime").print_stats(30)
            for line in text.getvalue().splitlines():
                say(f"READER {len(reads)} {line.replace(os.getcwd(), '')[-170:]}")
        for function, used in spent.most_common(90):
            say(f"READFN {used * 1000 / max(1, len(reads)):6.1f} ms cpu {function}")
        for leaf, used in lines.most_common(25):
            say(f"READAT {used * 1000 / max(1, len(reads)):6.1f} ms cpu {leaf[:330]}")
        if samples:
            for name in ("adding", "dropping"):
                wall, used, leaves = Counter(), Counter(), Counter()
                saves = [item for item in kept if item[0] == name]
                for _index, mine in saves:
                    for took, burned, leaf, found in mine:
                        for function in {entry.rsplit(":", 1)[0] for entry in found}:
                            wall[function] += took
                            used[function] += burned
                        leaves[" < ".join([leaf, *found[:5]])] += took
                count = max(1, len(saves))
                for function, took in wall.most_common(75)[16:]:
                    say(f"HOLDFN {name} {took * 1000 / count:6.1f} ms elapsed {used[function] * 1000 / count:6.1f} ms cpu {function}")
                for leaf, took in leaves.most_common(20):
                    say(f"HOLDAT {name} {took * 1000 / count:6.1f} ms {leaf[:330]}")

    kept, kinds, current = [], [], ["other"]
    save = drill.save_as_client

    def saving(root, principal, arguments, **more):
        current[0] = "dropping" if arguments["changes"]["about"] is None else "adding"
        try:
            return save(root, principal, arguments, **more)
        finally:
            current[0] = "other"

    monkeypatch.setattr(drill, "save_as_client", saving)

    def named(frame):
        leaf, found = f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_code.co_name}", []
        while frame is not None:
            path = frame.f_code.co_filename
            if "/evermatter/" in path:
                found.append(f"{os.path.basename(path)[:-3]}.{frame.f_code.co_name}:{frame.f_lineno}")
            frame = frame.f_back
        return leaf, found

    import gc

    collections, busy, active = [], [], {}

    def collected(phase, info):
        if phase == "start":
            active[threading.get_ident()] = time.monotonic()
        elif threading.get_ident() in active:
            began = active.pop(threading.get_ident())
            took = (time.monotonic() - began) * 1000
            if took > 3:
                collections.append((began, took, info["generation"], threading.current_thread().name[:24]))

    gc.callbacks.append(collected)

    def sample_all():
        before = {}
        while not done.wait(0.004):
            now, frames = time.monotonic(), sys._current_frames()
            for thread in threading.enumerate():
                if thread.ident == threading.get_ident() or thread.ident not in frames:
                    continue
                try:
                    used = time.clock_gettime(time.pthread_getcpuclockid(thread.ident))
                except OSError:
                    continue
                if used - before.get(thread.ident, used) > 0.0004:
                    leaf, found = named(frames[thread.ident])
                    busy.append((now, thread.name[:24], (used - before[thread.ident]) * 1000, " < ".join([leaf, *found[:3]])))
                before[thread.ident] = used
            if len(busy) > 40000:
                del busy[:-20000]

    def slow(began, end, hold_ms, used, mine):
        say(f"SLOW {current[0]} {len(held)} elapsed {hold_ms:.0f} cpu {used:.0f} gc {[(round(took), gen, who) for at, took, gen, who in collections if began <= at + took / 1000 and at <= end]}")
        wait = Counter()
        for took, burned, leaf, found in mine:
            wait[" < ".join([leaf, *found[:4]])] += took - burned
        for leaf, took in wait.most_common(5):
            say(f"SLOW   waits {took * 1000:6.1f} {leaf[:260]}")
        burnt, where = Counter(), Counter()
        for at, who, burned, leaf in busy:
            if began <= at <= end + 0.005:
                burnt[who] += burned
                where[who, leaf] += burned
        say(f"SLOW   threads {[(who, round(burned)) for who, burned in burnt.most_common(6)]}")
        for (who, leaf), burned in where.most_common(5):
            say(f"SLOW   burns {burned:6.1f} {who} {leaf[:220]}")

    def sample():
        last, burned, whose = time.monotonic(), 0.0, None
        while not done.wait(0.003):
            now = time.monotonic()
            for state in list(states.values()):
                owner = state.owner_thread
                began = state.acquired_at
                if owner is None or began is None or state.holder_kind != "command":
                    continue
                used = time.clock_gettime(time.pthread_getcpuclockid(owner))
                frame = sys._current_frames().get(owner)
                if frame is not None:
                    before = burned if whose == began else clocks.get(owner, used)
                    samples.append((now, now - max(last, began), used - before, *named(frame)))
                burned, whose = used, began
            last = now

    def hold(self, **arguments):
        states[id(mutation_lock._state_for(self.lock_path))] = mutation_lock._state_for(self.lock_path)
        inner = entered(self, **arguments)

        @contextlib.contextmanager
        def timed():
            with inner as value:
                me = threading.get_ident()
                if mutation_lock._state_for(self.lock_path).depth == 1:
                    clocks[me] = clocks[me, self.lock_path] = time.thread_time()
                    clocks[me, "switches"] = waits()
                try:
                    yield value
                finally:
                    if mutation_lock._state_for(self.lock_path).depth == 1:
                        clocks[me, "used", self.lock_path] = time.thread_time() - clocks[me, self.lock_path]
                        clocks[me, "waited"] = waits() - clocks[me, "switches"]
        return timed()

    def waits():
        import resource
        usage = resource.getrusage(resource.RUSAGE_THREAD)
        return usage.ru_nvcsw + usage.ru_nivcsw

    def feed_hold_bar(self, operation, holder_kind, hold_ms):
        end, me = time.monotonic(), threading.get_ident()
        if holder_kind == "command" and hold_ms > 1:
            began = end - hold_ms / 1000 - 0.005
            held.append(hold_ms)
            cpu.append(clocks[me, "used", self.lock_path] * 1000)
            faults.append(clocks[me, "waited"])
            kinds.append(current[0])
            kept.append((current[0], [item[1:] for item in samples if item[0] >= began]))
            if os.environ.get("HUB_SLOW") and hold_ms - cpu[-1] > 40:
                slow(began, end, hold_ms, cpu[-1], kept[-1][1])
            if len(samples) > 5000:
                del samples[:-1000]
            if len(held) == STOP:
                report()
                os._exit(0)
        return feed(self, operation, holder_kind, hold_ms)

    monkeypatch.setattr(lock_class, "_hold", hold)
    monkeypatch.setattr(lock_class, "_feed_hold_bar", feed_hold_bar)
    if os.environ.get("HUB_TRACE"):
        import traceback

        from evermatter.collection_store import governance, history

        verify, event, clear, finish = history.verify, history.verify_event, governance.ReleaseCache.clear, governance.ReleaseCache.finish
        events = [0]

        def counted(*rest, **more):
            events[0] += 1
            return event(*rest, **more)

        def verified(conn, cid, **more):
            kept_from, events[0] = more["proofs"].store[0] if more.get("proofs") else None, 0
            try:
                return verify(conn, cid, **more)
            finally:
                say(f"TRACE verify from {kept_from} events {events[0]} {current[0]}")

        def cleared(cache, **more):
            if cache.history.store[0]:
                calls = " < ".join(f"{one.filename.rsplit('/', 1)[-1]}:{one.lineno}" for one in reversed(traceback.extract_stack()[-9:-1]))
                say(f"TRACE clear {cache.last_drop} {calls}")
            return clear(cache, **more)

        def finished(cache, committed):
            before, owner = cache.history.store[0], cache.owner
            finish(cache, committed)
            if cache.history.store[0] < before:
                say(f"TRACE finish {committed} {owner} {before} -> {cache.history.store[0]} {cache.last_drop}")

        monkeypatch.setattr(history, "verify", verified)
        monkeypatch.setattr(history, "verify_event", counted)
        monkeypatch.setattr(governance.ReleaseCache, "clear", cleared)
        monkeypatch.setattr(governance.ReleaseCache, "finish", finished)
    def sample_reader():
        last, burned, whose = time.monotonic(), 0.0, None
        while not done.wait(0.004):
            now = time.monotonic()
            for thread in threading.enumerate():
                if not thread.name.startswith("ThreadPoolExecutor") or thread.ident not in reading:
                    continue
                used = time.clock_gettime(time.pthread_getcpuclockid(thread.ident))
                frame = sys._current_frames().get(thread.ident)
                if frame is not None and whose == thread.ident and used > burned:
                    leaf, found = named(frame)
                    for function in {entry.rsplit(":", 1)[0] for entry in found}:
                        spent[function] += used - burned
                    if found:
                        lines[" < ".join([leaf, *found[:7]])] += used - burned
                burned, whose = used, thread.ident
            last = now

    spent, lines, reading = Counter(), Counter(), set()
    if os.environ.get("HUB_READER"):
        threading.Thread(target=sample_reader, daemon=True).start()
    if os.environ.get("HUB_SLOW"):
        threading.Thread(target=sample_all, daemon=True).start()
    if os.environ.get("HUB_SAMPLE"):
        threading.Thread(target=sample, daemon=True).start()
    from evermatter.governance import egress as reader_side
    levels, reads = reader_side.path_levels, []
    import cProfile

    profiler = cProfile.Profile()

    def path_levels(*rest, **more):
        if not threading.current_thread().name.startswith("ThreadPoolExecutor"):
            return levels(*rest, **more)
        if os.environ.get("HUB_NOREADER"):
            time.sleep(5)
        reads.append(time.thread_time() * 1000)
        reading.add(threading.get_ident())
        if os.environ.get("HUB_PROFILE") and len(reads) == 2:
            profiler.enable()
        return levels(*rest, **more)

    monkeypatch.setattr(reader_side, "path_levels", path_levels)
    try:
        drill.lineage_hub_holds(stored, PAGES, LINKS, tmp_path, monkeypatch)
    finally:
        done.set()
        if held:
            report()
        if os.environ.get("HUB_SWITCH_MS"):
            sys.setswitchinterval(interval)

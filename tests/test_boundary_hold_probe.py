"""Measure what runs while a governed record save holds the vault boundary."""
from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
import traceback
import uuid
from collections import Counter

import pytest
import test_records_contention_drill as records_drill
import test_served_write_load as drill
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored  # noqa: F401

from evermatter.collection_store import runtime

OUT = os.environ.get("HUB_OUT", "/tmp/hub.txt")
PAGES, LINKS = int(os.environ.get("HUB_PAGES", "300")), int(os.environ.get("HUB_LINKS", "200"))
CLIENT = os.environ.get("HUB_CLIENT") == "1"
FOLLOW = os.environ.get("HUB_FOLLOW") == "1"
BEGAN = time.monotonic()


def say(text):
    with open(OUT, "a") as out:
        out.write(f"{time.monotonic() - BEGAN:8.2f} {text}\n")


def chain(error):
    parts = []
    while error is not None and len(parts) < 6:
        frames = traceback.extract_tb(error.__traceback__)
        where = " > ".join(f"{os.path.basename(frame.filename)}:{frame.lineno}:{frame.name}" for frame in frames[-7:])
        parts.append(f"{type(error).__name__}({getattr(error, 'code', None)} {str(error)[:160]!r} "
                     f"{str(getattr(error, 'details', None))[:200]}) at {where}")
        error = error.__cause__ or error.__context__
    return "\n             from ".join(parts)


class Frames:
    """Where each thread of the product stands, while one step runs."""

    def __init__(self, depth=9):
        self.seen, self.stop, self.depth = Counter(), threading.Event(), depth
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        while not self.stop.wait(0.05):
            names = {thread.ident: thread.name for thread in threading.enumerate()}
            for ident, frame in list(sys._current_frames().items()):
                if ident == threading.get_ident():
                    continue
                leaf, found = f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_code.co_name}", []
                while frame is not None:
                    if "/evermatter/" in frame.f_code.co_filename:
                        found.append(f"{os.path.basename(frame.f_code.co_filename)[:-3]}.{frame.f_code.co_name}:{frame.f_lineno}")
                    frame = frame.f_back
                if found:
                    self.seen[f"[{names.get(ident)}] " + " < ".join([leaf, *found[:self.depth]])] += 1

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_error):
        self.stop.set()
        self.thread.join(2)

    def lines(self, most=7):
        return "".join(f"\n             {count * 50} ms {where[:420]}" for where, count in self.seen.most_common(most))


@pytest.mark.timeout(5400)
def test_lane_hub(stored, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_METRICS", raising=False)
    say(f"start pages {PAGES} links {LINKS}")
    drill.prepare_seed(stored, PAGES, LINKS, 5)
    say("seeded")
    if os.environ.get("HUB_OVERLAY"):
        from evermatter.vault_store import sensitivity_lineage

        monkeypatch.setattr(sensitivity_lineage, "OVERLAY_ITEMS", int(os.environ["HUB_OVERLAY"]))
    seen, slow = Counter(), []
    terminal, call_as = runtime.StoreServer.read_write_terminal, records_drill.call_as

    def read_write_terminal(self, work):
        began = time.monotonic()
        opened = []

        def timed():
            opened.append(time.monotonic() - began)
            return work()

        with Frames() as frames:
            try:
                return terminal(self, timed)
            except BaseException as error:
                failed = error
        if time.monotonic() - began > 1:
            say(f"during the reply's {time.monotonic() - began:.2f} s:{frames.lines()}")
        for error in (failed,):
            say(f"terminal failed after {time.monotonic() - began:.2f} s, work began at {opened}: {chain(error)}")
            raise error

    occupancy, publishing = runtime._store_thread_occupancy, runtime.StoreServer.publication_turn

    @contextlib.contextmanager
    def occupied(server, execution, site, *rest):
        began = time.monotonic()
        try:
            with occupancy(server, execution, site, *rest):
                yield
        finally:
            if (took := time.monotonic() - began) > 1:
                say(f"turn {execution} {site} {took:.2f} s")

    @contextlib.contextmanager
    def publication(self, **arguments):
        with publishing(self, **arguments):
            began = time.monotonic()
            with Frames(14) as frames:
                yield
            if (took := time.monotonic() - began) > 1:
                say(f"publication step {took:.2f} s:{frames.lines()}")

    def called(root, principal, arguments):
        arguments = {**arguments, "idempotency_key": f"hub-{uuid.uuid4()}"} if CLIENT else arguments
        began = time.monotonic()
        try:
            reply = call_as(root, principal, arguments)
        except BaseException as error:
            say(f"call {sum(seen.values())} raised after {time.monotonic() - began:.2f} s: {chain(error)}")
            raise
        took = time.monotonic() - began
        slow.append(took)
        seen[str(reply.get("outcome"))] += 1
        if sum(seen.values()) <= 2:
            say(f"reply {json.dumps(reply)[:900]}")
        if reply.get("outcome") == "committed":
            return reply
        say(f"ODD reply of call {sum(seen.values())} after {took:.2f} s: {json.dumps(reply)[:1500]}")
        if CLIENT:
            for attempt in range(60):
                time.sleep(0.5)
                again = call_as(root, principal, arguments)
                say(f"the same save with its key, resend {attempt + 1}: {json.dumps(again)[:420]}")
                if again.get("outcome") == "committed":
                    return again
            return again
        name = {"collection": arguments["collection"]}
        guards = None
        for attempt in range(40):
            try:
                found = call_as(root, principal, {"action": "query", **name, "limit": 5})
                guards = call_as(root, principal, {"action": "inspect", **name})["lifecycle_guards"]
                say(f"read back at attempt {attempt}: {json.dumps(found)[:900]} guards {json.dumps(guards)[:300]}")
                break
            except Exception as error:  # noqa: BLE001 - a probe writes down what a client would meet
                say(f"read back refused at attempt {attempt}: {chain(error)[:600]}")
                time.sleep(0.25)
        try:
            again = call_as(root, principal, arguments)
            say(f"the same save again: {json.dumps(again)[:600]}")
        except Exception as error:  # noqa: BLE001
            say(f"the same save again raised: {type(error).__name__} {getattr(error, 'code', None)} {str(error)[:300]}")
        if FOLLOW and guards is not None:
            row = found["rows"][0]
            return {"outcome": "committed", "after_container_hash": guards["expected_container_hash"],
                    "after_item_hash": row.get("_version") or row.get("item_version")}
        return reply

    monkeypatch.setattr(runtime.StoreServer, "read_write_terminal", read_write_terminal)
    monkeypatch.setattr(records_drill, "call_as", called)
    monkeypatch.setattr(runtime, "_store_thread_occupancy", occupied)
    monkeypatch.setattr(runtime.StoreServer, "publication_turn", publication)
    import gc

    from evermatter import latency_watch
    held, collected, stalls, began = [], [], [], [0.0]
    original_hold = latency_watch.observe_hold

    def observe_hold(root, *, operation, holder_kind, hold_ms):
        held.append((round(hold_ms, 1), operation, holder_kind, round(time.monotonic() - BEGAN, 2)))
        return original_hold(root, operation=operation, holder_kind=holder_kind, hold_ms=hold_ms)

    def on_gc(phase, info):
        if phase == "start":
            began[0] = time.monotonic()
        else:
            collected.append((round((time.monotonic() - began[0]) * 1000, 1), info["generation"], round(time.monotonic() - BEGAN, 2)))

    def stalled():
        while not done.is_set():
            at = time.monotonic()
            time.sleep(0.005)
            late = (time.monotonic() - at) * 1000 - 5
            if late > 30:
                stalls.append((round(late, 1), round(time.monotonic() - BEGAN, 2)))

    done = threading.Event()
    from evermatter import mutation_lock
    states, samples, store_samples = {}, [], []
    inclusive, stacks, store_stacks, wide = Counter(), Counter(), Counter(), []
    lock_class = next(value for value in vars(mutation_lock).values()
                      if isinstance(value, type) and "_feed_hold_bar" in vars(value))
    feed = lock_class._feed_hold_bar

    def named(frame):
        leaf = f"{os.path.basename(frame.f_code.co_filename)}:{frame.f_code.co_name}"
        found = []
        while frame is not None:
            name = frame.f_code.co_filename
            if "/evermatter/" in name:
                found.append(f"{os.path.basename(name)[:-3]}.{frame.f_code.co_name}:{frame.f_lineno}")
            frame = frame.f_back
        return leaf, found

    def sample():
        last = time.monotonic()
        while not done.wait(0.004):
            now = time.monotonic()
            frames = sys._current_frames()
            names = {thread.ident: thread.name for thread in threading.enumerate()}
            for state in list(states.values()):
                owner = state.owner_thread
                if state.acquired_at is None or state.holder_kind != "command" or owner not in frames:
                    continue
                samples.append((now, owner, now - max(last, state.acquired_at), *named(frames[owner])))
                for ident, frame in frames.items():
                    if ident not in (owner, threading.get_ident()):
                        leaf, found = named(frame)
                        if found:
                            store_samples.append((now, owner, now - max(last, state.acquired_at), f"[{names.get(ident)}] {leaf}", found))
            del frames
            last = now

    def report():
        count = max(1, len(wide))
        say(f"HOLDWIDE saves {len(wide)}, medians hold/gc/sampled "
            f"{[sorted(column)[len(column) // 2] for column in zip(*wide)] if wide else None} first {wide[:14]}")
        for name, took in inclusive.most_common(60):
            say(f"HOLDFN {took * 1000 / count:7.1f} ms a save {name}")
        for name, took in stacks.most_common(24):
            say(f"HOLDAT {took * 1000 / count:7.1f} ms a save {name[:420]}")
        for name, took in store_stacks.most_common(12):
            say(f"HOLDBESIDE {took * 1000 / count:7.1f} ms a save {name[:380]}")

    def feed_hold_bar(self, operation, holder_kind, hold_ms):
        end, start, me = time.monotonic(), time.monotonic() - hold_ms / 1000 - 0.01, threading.get_ident()
        if holder_kind == "command" and hold_ms > 1:
            mine = [item for item in samples if item[0] >= start]
            for _at, _owner, took, leaf, found in mine:
                for function in {name.rsplit(":", 1)[0] for name in found}:
                    inclusive[function] += took
                stacks[" < ".join([leaf, *found[:7]])] += took
            for _at, _owner, took, leaf, found in store_samples:
                if _at >= start:
                    store_stacks[" < ".join([leaf, *found[:6]])] += took
            pauses = sum(ms for ms, _generation, at in collected if BEGAN + at >= start and BEGAN + at <= end + 0.01)
            wide.append((round(hold_ms), round(pauses), round(sum(item[2] for item in mine) * 1000)))
            limit = int(os.environ.get("HUB_STOP", "0"))
            if limit and len(wide) == limit:
                report()
                os._exit(0)
        while samples and samples[0][0] < end - 20:
            samples.pop(0)
        while store_samples and store_samples[0][0] < end - 20:
            store_samples.pop(0)
        return feed(self, operation, holder_kind, hold_ms)

    entered = lock_class._hold

    def hold(self, **arguments):
        state = mutation_lock._state_for(self.lock_path)
        states[id(state)] = state
        return entered(self, **arguments)

    monkeypatch.setattr(lock_class, "_hold", hold)
    monkeypatch.setattr(lock_class, "_feed_hold_bar", feed_hold_bar)
    threading.Thread(target=sample, daemon=True).start()
    if os.environ.get("HUB_NOGC"):
        settle_once, off = drill.store_thread, []

        @contextlib.contextmanager
        def without_collection(*rest, **named_rest):
            with settle_once(*rest, **named_rest):
                gc.collect()
                gc.disable()
                try:
                    yield
                finally:
                    gc.enable()

        monkeypatch.setattr(drill, "store_thread", without_collection)
    if os.environ.get("HUB_NOREADER"):
        from evermatter import egress as reader_side
        levels = reader_side.path_levels
        monkeypatch.setattr(reader_side, "path_levels", lambda root, basis, paths, *rest, **more: (
            time.sleep(0.5) or levels(root, basis, paths, *rest, **more)
            if threading.current_thread().name.startswith("ThreadPoolExecutor") else levels(root, basis, paths, *rest, **more)))
    monkeypatch.setattr(latency_watch, "observe_hold", observe_hold)
    gc.callbacks.append(on_gc)
    threading.Thread(target=stalled, daemon=True).start()
    try:
        hold = drill.lineage_hub_holds(stored, PAGES, LINKS, tmp_path, monkeypatch)
        done.set()
        gc.callbacks.remove(on_gc)
        saves = sorted((h for h in held if h[2] == "command"), reverse=True)[:]
        say("HOLD " + json.dumps({k: v for k, v in hold.items() if not k.startswith("boundary") and k not in ("surface", "contract_revision", "requirement", "provenance")}, default=str)[:900])
        say(f"HOLDS {len(saves)} median {saves[len(saves) // 2][0] if saves else None} top {saves[:12]}")
        report()
        say(f"HOLDSGC {sorted(collected, reverse=True)[:8]}")
        say(f"HOLDSTALL {len(stalls)} top {sorted(stalls, reverse=True)[:8]}")
    finally:
        slow.sort()
        say(f"calls {dict(seen)} slowest {[round(took, 2) for took in slow[-6:]]}")

"""A twin of the comparison that also tells what the due list, the title map and the corpus did. A probe, not a test."""

from __future__ import annotations

import functools
import json
import os
import sys
import threading
import time
from pathlib import Path

from write_conformance import child

BEGAN = time.perf_counter()
WATCHED = os.environ.get("PROBE_TITLE", "Anchor yards")
FLIP = set(filter(None, os.environ.get("PROBE_FLIP", "").split(",")))


STEPS = []


def say(*parts):
    print(f"PROBE {time.perf_counter() - BEGAN:8.3f} {threading.current_thread().name[:28]:28}", *parts, flush=True)


def wrap(module, name, before=None, after=None):
    made = getattr(module, name)

    @functools.wraps(made)
    def wrapped(*arguments, **options):
        kept = before(*arguments, **options) if before else None
        found = made(*arguments, **options)
        if after:
            after(kept, found, *arguments, **options)
        return found

    setattr(module, name, wrapped)


def corpus_state(root):
    from evermatter import semantic_contract as sc

    entry = sc._CORPUS_CONTEXT_CACHE.get(sc._corpus_cache_key(Path(root)))
    if entry is None:
        return map_state(root) + ", no corpus"
    census, context = entry
    named = sorted(str(item[0]) for item in census if f"/{WATCHED}/" in str(item[0]))
    pages = sorted(path for path in context.pages if f"/{WATCHED}/" in path)
    titles = {title: context.resolver_titles.get(title) for title in (WATCHED.casefold(), f"{WATCHED.casefold()}: summary")}
    disk = sorted(path.relative_to(root).as_posix() for path in Path(root).rglob("*.md") if f"/{WATCHED}/" in path.as_posix())
    return map_state(root) + f", corpus: point {sc._store_census_point(census)} census {len(named)} pages {len(pages)} titles {titles} disk {len(disk)}"


def map_state(root):
    from evermatter import find
    from evermatter.vault_store import read

    disk = sorted(path.relative_to(root).as_posix() for path in Path(root).rglob("*.md") if f"/{WATCHED}/" in path.as_posix())
    held = find._RESOLVER_CACHE.get(Path(root))
    now = read.scope_triple(Path(root), "vault")
    names = held and [title for title in held[1].titles if WATCHED.casefold() in title]
    return f"now {short(now)}, map {held and short(held[0])} knows {names}, files on disk {len(disk)}"


def short(key):
    count, revision, text = key
    return f"{count}/{revision}/{text.split(':')[2][:6]}"


def builders():
    import traceback

    from evermatter import find

    made = find._publish_query_resolver

    def published(root, key, resolver, checkpoint):
        called = [f"{Path(frame.filename).stem}.{frame.name}" for frame in traceback.extract_stack()[:-1] if "evermatter" in frame.filename or "conformance" in frame.filename]
        say("BUILT the map", short(key), "for", " < ".join(reversed(called[-9:])))
        return made(root, key, resolver, checkpoint)

    find._publish_query_resolver = published


def imported(vault):
    """What the service's file watcher does with the events of these files."""
    from evermatter.vault_store import importer

    rels = sorted(path.relative_to(vault).as_posix() for path in Path(vault).rglob("*.md") if f"/{WATCHED}/" in path.as_posix())
    before = map_state(vault)
    report = importer.Importer(Path(vault)).import_paths(rels)
    say("IMPORTER", {"refreshed": len(report.refreshed), "unjudged": report.unjudged}, "|", before, "->", map_state(vault))


def watched(vault, wait):
    """The service's own file watcher, started before the first step. A read waits until the key has moved, or 20 seconds."""
    from evermatter import file_watcher
    from evermatter.vault_store import importer, read

    if not WATCHERS:
        os.environ.pop("EVERMATTER_DISABLE_FILE_WATCHER", None)
        WATCHERS.append(file_watcher.FileWatcher(Path(vault), importer=importer.Importer(Path(vault))))
        say("WATCHER started", WATCHERS[0].start())
        time.sleep(3)
        return
    if wait:
        before, began = read.scope_triple(Path(vault), "vault"), time.perf_counter()
        while read.scope_triple(Path(vault), "vault") == before and time.perf_counter() - began < 20:
            time.sleep(0.05)
        say("WATCHER moved the key", read.scope_triple(Path(vault), "vault") != before, f"after {time.perf_counter() - began:.2f} s more", map_state(vault))


WATCHERS = []


def watch_titles():
    from evermatter import find
    from evermatter import semantic_contract as sc
    from evermatter.collection_store import runtime

    def saw(label, pick):
        def after(_kept, found, *arguments, **options):
            say(label, pick(found, arguments, options), "|", corpus_state(arguments[0]))
        return after

    wrap(sc, "advance_corpus_to_audit_point", after=saw("advance", lambda found, _a, o: (found, "reader" if o.get("for_reader") else "hook", sorted(o.get("named", ()))[:8])))
    wrap(sc, "_advance_unowned_files", after=saw("unowned files", lambda found, _a, _o: found is not None))
    wrap(sc, "publish_store_corpus", after=saw("publish", lambda found, _a, _o: found))
    wrap(sc, "current_store_writer_resolver", after=saw("maps of the corpus", lambda found, _a, _o: found and found.titles.get(WATCHED.casefold())))
    wrap(find, "_schedule_query_resolver_rebuild", after=saw("asked for a build", lambda _f, _a, _o: ""))
    wrap(runtime, "request_corpus_warm", after=saw("asked for a warm", lambda found, _a, _o: found))

    def reconciled(_kept, found, root, context, changed, **options):
        if any(f"/{WATCHED}/" in path for path in changed):
            say("page delta", {path: (root / path).exists() for path in changed}, "->", None if found is None else {
                path: path in found.pages for path in changed})

    wrap(sc, "_reconcile_markdown_delta", after=reconciled)


def page_state(root, path):
    from evermatter import audit, find

    page = find._CACHE.get(Path(root) / path, Path(root))
    if page is None:
        return None
    front = page.frontmatter
    return audit._page_signal_version(page), {name: front.get(name) for name in ("processing_state", "extracted_by", "binary_mtime_ns")}, len(front)


def watch_due():
    from evermatter import (
        client_artifacts,
        due_state,
        due_state_queue,
        ownership_rotation,
        save_door,
    )
    from evermatter.collection_store import runtime
    from evermatter.vault_store import foreign_commits

    apply = due_state_queue._Projection._apply

    def applied(this, item, payload, read_to):
        before = due_state._ledger_section(this.root, payload)
        found, ok = apply(this, item, payload, read_to)
        say("applied", "merge" if item.merge else "commit", item.seq, item.points and item.points.audit, "ok" if ok else "FAILED",
            "count", before.get("writes"), "->", due_state._ledger_section(this.root, found).get("writes"),
            "list", "kept" if found is payload else f"new, its copy {(found.get('emission') or {}).get('writes')}")
        return found, ok

    due_state_queue._Projection._apply = applied
    append = due_state_queue._Projection.append

    def appended(this, work, *, points, merge):
        item = append(this, work, points=points, merge=merge)
        say("queued", "merge" if merge else "commit", item.seq, points and points.audit)
        return item

    due_state_queue._Projection.append = appended

    def delta(vault_root, writes, *arguments, **options):
        if due_state_queue.draining(vault_root) is None:
            return
        for write in writes:
            say("the delta reads", write.path, page_state(vault_root, write.path), "governed", options.get("governed"))

    inner = due_state.apply_write_deltas.__wrapped__
    source = due_state._source_findings

    def findings(vault_root, paths, episodes, *, resolver):
        found = source(vault_root, paths, episodes, resolver=resolver)
        for finding in found:
            say("item of", finding.path, (finding.meta or {}).get("signal_version"), page_state(vault_root, finding.path))
        return found

    due_state._source_findings = findings
    del inner, delta
    wrap(client_artifacts, "_schedule_media", before=lambda _m, root, stored, *_a, **_o: say("media begins", stored, page_state(root, f"{stored}.md")),
         after=lambda _k, _f, _m, root, stored, *_a, **_o: say("media ended", stored, page_state(root, f"{stored}.md")))
    if "refresh-after-media" in FLIP:
        def refreshed(_kept, _found, _manager, root, stored, *_a, **_o):
            due_state.refresh_after_writes(Path(root), [due_state.PageWrite(f"{stored}.md")], governed=())

        wrap(client_artifacts, "_schedule_media", after=refreshed)
    wrap(ownership_rotation, "mark_asked", after=lambda _k, found, *_a, **_o: say("asked whose", len(found)))
    wrap(foreign_commits, "look", after=lambda _k, found, *_a, **_o: found and say("follows", found.governed, "point", found.points.audit))

    if "ask-last" in FLIP or "ask-first" in FLIP:
        ask, follow = save_door._ask_whose, runtime.StoreServer._follow_core

        def ask_last(root, path):
            until = time.perf_counter() + 5
            while time.perf_counter() < until:
                followed = foreign_commits._FOLLOWED.get(Path(root).resolve())
                if followed is None or not (followed.owes or followed.offering):
                    break
                time.sleep(0.005)
            time.sleep(0.05)
            ask(root, path)

        def follow_late(this):
            followed = foreign_commits._FOLLOWED.get(this.root)
            if followed is not None and followed.owes:
                time.sleep(0.4)
            follow(this)

        if "ask-last" in FLIP:
            save_door._ask_whose = ask_last
        else:
            runtime.StoreServer._follow_core = follow_late


def recount(vault):
    """What a whole count says of each waiting Source, beside what the list holds."""
    from evermatter import due_state, due_state_queue
    from evermatter.governance import principal

    def items(payload):
        rows = ((payload or {}).get("categories") or {}).get("unprocessed_source") or {}
        return {path: [entry.get("fingerprint") for entry in due_state._unbucket(bucket)] for path, bucket in rows.items()}

    with principal.library_scope():
        held = items(due_state.load(vault))
        point = due_state_queue._snapshot_points(Path(vault).resolve())
        covered = due_state_queue._read_covered(Path(vault).resolve())
        whole = items(due_state.reconcile(vault))
    moved = {path: (held.get(path), whole.get(path)) for path in held.keys() | whole.keys() if held.get(path) != whole.get(path)}
    say("RECOUNT", len(whole), "items,", len(moved), "of them another:", json.dumps(moved), "log at", point and point.audit, "list covers", covered)


if "resident" in FLIP:
    from read_conformance import environment

    isolate = environment.isolate
    environment.isolate = lambda root, state_root=None, profile="lexical", *, resident=True: isolate(root, state_root, profile, resident=True)

twin, proofs, titles = child._twin, child._proofs, child._titles_at_hand


async def probed(arguments, sources):
    watch_due()
    builders()
    if "titles" in os.environ.get("PROBE_WATCH", ""):
        watch_titles()
    step = sources.step

    def stepped(name):
        STEPS.append(name)
        say("STEP", name)
        return step(name)

    sources.step = stepped
    os.environ["PROBE_VAULT"] = str(Path(arguments.vault or Path(arguments.work) / "vault"))
    return await twin(arguments, sources)


def proved(store, whole):
    recount(Path(os.environ["PROBE_VAULT"]))
    return proofs(store, whole)


def titled(vault, bring_up=True, left=None, *, targets=None):
    between = targets is None and left is None and not bring_up is False and STEPS
    say("BEFORE A LOOK", "for a read" if targets is not None else "in the middle of the step" if between else "for a save", map_state(vault))
    if between and "no-look-between" in FLIP:
        say("FLIP: no look between the other writer and the save")
        return False, None
    if targets is not None and "importer" in FLIP:
        imported(vault)
    if "watcher" in FLIP:
        watched(vault, targets is not None)
    found = titles(vault, bring_up, left, targets=targets)
    if targets is not None:
        say("TITLES", {name: targets.get(name) for name in (WATCHED.casefold(), f"{WATCHED.casefold()}: summary")}, "|", corpus_state(vault))
    return found


child._twin, child._proofs, child._titles_at_hand = probed, proved, titled

if os.environ.get("PROBE_SHADOWED"):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "native"))
    from read_conformance import fixtures
    from test_shadowed_relation import served_cases, small_vault
    from write_conformance.cases import BY_ID

    fixtures.steps = small_vault
    BY_ID.update({case.id: case for case in served_cases()})

if __name__ == "__main__":
    raise SystemExit(child.main(sys.argv[1:]))

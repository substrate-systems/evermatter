"""Temporary: what one upkeep tick costs in store mode on an invented vault."""
import cProfile, io, os, pstats, time
import dreamer_fixture as fx
import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_projector import commit, stored, writer  # noqa: F401
from evermatter import dreamer, dreamer_store, freshness, semantic_contract
from evermatter.vault_store import derivation, write

KB = "Knowledge Base"
SIZES = [int(x) for x in os.environ.get("PACE_SIZES", "4000,16000").split(",")]


def pages(n):
    for s in range(max(1, n // 20)):
        rel = f"{KB}/Sources/report-{s:05d}.md"
        yield rel, fx.with_id(fx.source(f"Report {s:05d}"), rel)
    for e in range(max(1, n // 50)):
        rel = f"{KB}/Entities/Concepts/device-{e:05d}.md"
        yield rel, fx.with_id(fx.entity().replace("Orbit Pump", f"Device {e:05d}"), rel)
    for i in range(n):
        rel = f"{KB}/Notes/Insights/note-{i:05d}.md"
        near = [f"Notes/Insights/note-{(i + k) % n:05d}" for k in (1, 7, 31)]
        links = " ".join(f"[[{x}]]" for x in near) + f" [[Entities/Concepts/device-{i % max(1, n // 50):05d}]]"
        text = fx.insight(
            f"Note {i:05d}", sources=[f"report-{i % max(1, n // 20):05d}"], updated="2026-05-01",
            links=links, observation=f"Fact {i} from the shared report about flow {i % 17}.",
            extra="".join(f"- [finding] Detail {i}-{k} on pressure and heat.\n" for k in range(8))
            + fx.relations(("relates_to", near[0])),
        ).replace("status: active\n", f"status: active\ntags:\n  - topic-{i % 40}\n  - Area_{i % 9}\n", 1)
        yield rel, fx.with_id(text, rel)


def show(label, results, took):
    n = sum(len(r.processed) for r in results); cpu = sum(r.cpu for r in results)
    stops = {}
    for r in results: stops[r.stop_reason] = stops.get(r.stop_reason, 0) + 1
    print(f"PACE {label}: ticks {len(results)} pages {n} cpu {cpu:.2f}s cpu/page {1000*cpu/max(1,n):.0f}ms "
          f"cpu/tick {1000*cpu/len(results):.0f}ms wall {took:.1f}s stops {stops} errors {[r.error_code for r in results if r.error_code][:2]}", flush=True)


@pytest.mark.parametrize("n", SIZES)
def test_pace(stored, writer, monkeypatch, n):  # noqa: F811
    freshness.clear(); dreamer.reset_for_tests(); dreamer_store.clear_reader_memo()
    batch = []; t = time.time()
    for rel, text in pages(n):
        batch.append(write.PagePut(rel, text.encode()))
        if len(batch) == 200:
            commit(writer, puts=tuple(batch)); batch = []
    if batch: commit(writer, puts=tuple(batch))
    print(f"\nPACE n={n}: commits {time.time()-t:.0f}s", flush=True); t = time.time()
    derivation.drain(stored, writer)
    print(f"PACE n={n}: derivation {time.time()-t:.0f}s", flush=True)
    t = time.time(); monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False); semantic_contract.reset_corpus_context_cache(); semantic_contract.warm_corpus_context(stored); print(f"PACE n={n}: identity {time.time()-t:.0f}s", flush=True)
    def go(label, ticks, budget=None, profile=False):
        t = time.time(); p = cProfile.Profile() if profile else None
        if p: p.enable()
        rs = [dreamer.run_once(stored, budget=budget) for _ in range(ticks)]
        if p: p.disable()
        show(label, rs, time.time() - t)
        if p:
            for key, top in (("cumulative", 60), ("tottime", 25)):
                s = io.StringIO(); pstats.Stats(p, stream=s).strip_dirs().sort_stats(key).print_stats(top); print(s.getvalue()[:7000], flush=True)
    go(f"n={n} first", 1)
    go(f"n={n} today", 60)
    go(f"n={n} reseed ticks", 20, dreamer.Budget(cpu=1.0, wall=3.0))
    big = dreamer.Budget(pages=32, cpu=60.0, wall=120.0)
    go(f"n={n} 32-page ticks", 6, big)
    if os.environ.get("PACE_PROFILE") == "0": return
    go(f"n={n} today profiled", 30, None, True)
    go(f"n={n} 32-page profiled", 4, big, True)

"""Temporary: what the listing of repeated names costs in store mode on an invented vault."""
import cProfile, io, os, pstats, time
import dreamer_fixture as fx
import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_projector import commit, stored, writer  # noqa: F401
from evermatter import dreamer, dreamer_store, freshness, semantic_contract
from evermatter.vault_store import derivation, write

KB = "Knowledge Base"
SIZES = [int(x) for x in os.environ.get("PACE_SIZES", "1500,6000").split(",")]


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


@pytest.mark.parametrize("n", SIZES)
def test_listing(stored, writer, monkeypatch, n):  # noqa: F811
    from evermatter import commands
    from evermatter.governance import principal
    from evermatter.writer_lease import invoke_command
    freshness.clear(); batch = []; t = time.time()
    for rel, text in pages(n):
        batch.append(write.PagePut(rel, text.encode()))
        if len(batch) == 200:
            commit(writer, puts=tuple(batch)); batch = []
    if batch: commit(writer, puts=tuple(batch))
    derivation.drain(stored, writer)
    print(f"\nPACE n={n}: derived {time.time()-t:.0f}s", flush=True)
    from evermatter.vault_store import projector
    for _ in range(400):
        projector.Projector(stored, run=lambda work: work(writer)).run_pass()
        files = sum(1 for _ in (stored / KB).rglob("*.md"))
        if files >= n + max(1, n // 20) + max(1, n // 50): break
    print(f"PACE n={n}: files {files} after {time.time()-t:.0f}s", flush=True)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False); semantic_contract.reset_corpus_context_cache(); semantic_contract.warm_corpus_context(stored)
    print(f"\nPACE n={n}: built {time.time()-t:.0f}s", flush=True)
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "review_memory")
    def ask():
        with principal.request_scope(principal.RequestPrincipal(principal.OWNER_AUDIENCE, surface="mcp", remote_owner=True)):
            return invoke_command(command, stored, mode="attention", categories=["entity_recurrence"], limit=10)
    for k in range(3):
        t = time.time(); c = time.thread_time(); out = ask()
        print(f"PACE n={n} listing {k}: wall {time.time()-t:.2f}s cpu {time.thread_time()-c:.2f}s {str(out)[:160]!r}", flush=True)
    p = cProfile.Profile(); p.enable(); ask(); p.disable()
    for key, top in (("cumulative", 90), ("tottime", 30)):
        s = io.StringIO(); pstats.Stats(p, stream=s).strip_dirs().sort_stats(key).print_stats(top); print(s.getvalue()[:11000], flush=True)

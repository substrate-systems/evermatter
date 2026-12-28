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
    from test_vault_store_readers import restrict_external
    from test_vault_store_scope_pass import run_pass
    from evermatter.vault_store import read as store_read, scope_pass
    restrict_external(stored, 'tags: ["topic-3"]')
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
    run_pass(stored, writer, scope_pass.Retry(), limit=2000)
    print(f"PACE n={n}: files {files} after {time.time()-t:.0f}s", flush=True)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False); semantic_contract.reset_corpus_context_cache(); semantic_contract.warm_corpus_context(stored)
    print(f"\nPACE n={n}: built {time.time()-t:.0f}s", flush=True)
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "review_memory")
    WHO = {"owner": None, "remote": principal.RequestPrincipal(principal.OWNER_AUDIENCE, surface="mcp", remote_owner=True), "external": principal.RequestPrincipal("external", surface="mcp")}
    import contextlib
    def ask(who, probe=False):
        with (contextlib.nullcontext() if WHO[who] is None else principal.request_scope(WHO[who])):
            if probe:
                with store_read.request_snapshot(stored):
                    cut = store_read.page_cut(stored, "released_pages")
                    return f"cut {None if cut is None else len(cut.paths)} unfiltered {store_read.caller_unfiltered(stored)}"
            return invoke_command(command, stored, mode="attention", categories=["entity_recurrence"], limit=10)
    for who in WHO:
        print(f"PACE n={n} {who}: {ask(who, True)}", flush=True)
        for k in range(3):
            t = time.time(); c = time.thread_time(); out = ask(who)
            print(f"PACE n={n} {who} {k}: wall {time.time()-t:.2f}s cpu {time.thread_time()-c:.2f}s {str(out)[:90]!r}", flush=True)
    for who in ("owner", "remote"):
        print(f"PROFILE n={n} {who}", flush=True)
        p = cProfile.Profile(); p.enable(); ask(who); p.disable()
        for key, top in (("cumulative", 85), ("tottime", 25)):
            s = io.StringIO(); pstats.Stats(p, stream=s).strip_dirs().sort_stats(key).print_stats(top); print(s.getvalue()[:10000], flush=True)

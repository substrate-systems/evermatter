"""Before-and-after cost of recall's Records block and of a Records query (invented data, not a gate).

    python benchmarks/records_recall/latency.py build --src SRC --fixture VAULT --root DIR --rows N [--collections C]
    python benchmarks/records_recall/latency.py measure --src SRC --root DIR --label ARM --samples S --out FILE
    python benchmarks/records_recall/latency.py compare --base FILE... --head FILE...
    python benchmarks/records_recall/latency.py leads --src SRC --root DIR --repo CLONE --label ARM --out FILE
    python benchmarks/records_recall/latency.py compare-leads --base FILE --head FILE

`build` copies a fixture vault into DIR and adds one store-held Records collection, "Depot stock", with N rows and a
declared index on its date, and C - 1 further collections of N rows that no turn names. `measure` runs in a fresh process against one built DIR. It times recall for seven turns:
one that names the collection (a strong route), one that brushes it (a weak route), one that reaches a page of the
fixture and no collection, one that reaches nothing, one that names a word of a few rows, one with two words that every
row holds, and one that fills the word bounds. A release that indexes the words of rows builds that index first, and
the report holds the seconds of that pass, of a pass that finds nothing new, and the size of the file.
It also times the query that the block's call repeats. SRC is the `src` folder of the release under test, so one
script measures both arms, and the caller alternates the arms between rounds. `compare` pools each arm's rounds and
states each p95 change against the larger of 5% and the arms' own spread between rounds. `leads` runs recall once for
every query in the repository's committed query sets (read from CLONE) and keeps each packet's page leads in order;
`compare-leads` reports each query whose leads differ between two such runs. Machine state lives under DIR, never the
user's own.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import platform
import shutil
import sqlite3
import statistics
import sys
import time
from datetime import date, timedelta
from pathlib import Path

CID = "5d0c3a7e-2b9f-4c61-8e3a-7f1b2c4d5e6f"
PATH = "Knowledge Base/Records/Depot Stock/_collection.md"
EVIDENCE = "Knowledge Base/Evidence/depot-import.md"
TITLE = "Depot stock"
# A page lead and no collection is the turn most recalls are; the link lookup reads that page for Records links.
HELD = [f"v{a}{b}quor" for a in "abcdefgh" for b in "ijklmnop"]
TURNS = {"recall_strong": TITLE, "recall_weak": "check the depot", "recall_page": "percentage-based feature flag rollout",
         "recall_none": "What are the Cargo Sled constraints?", "recall_word_hit": "where did the zorblex end up",
         "recall_words_common": "please check whether the sled is fine",
         "recall_words_full": "check the sled " + " ".join(f"w{a}{b}quor" for a in "abcdefgh" for b in "ijklmnop"),
         # A long message whose every word some row holds: the most work for the choice among the rows.
         "recall_words_held": "check the sled " + " ".join(HELD[:61])}
QUERY = {"version": 1, "order_by": [{"field": "observed_on", "direction": "desc"}]}
BATCH, ASSETS = 500, 50
MANIFEST = (
    f"---\ntype: collection\nexomem_id: {CID}\ntitle: {TITLE}\nsemantic_profile: records\ncollection_version: 1\n"
    "schema_version: 1\nlifecycle: active\nview_mode: summary\n"
    "storage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n"
    "item_schema:\n  natural_key: [observed_on, asset]\n  fields:\n"
    "    observed_on: {type: date, required: true}\n    asset: {type: string, required: true}\n"
    "    state: {type: enum, enum: [in depot, out, repair]}\n    note: {type: string}\n"
    "indexes:\n  newest:\n    keys: [{field: observed_on, direction: desc}]\n---\n"
)


def _boot(src: str, root: Path) -> None:
    """Point every state path at this run's own root, then import the release under test, before anything else does."""
    os.environ["EVERMATTER_STATE_ROOT"] = str(root / "state")
    os.environ["EVERMATTER_WRITER_LEASE_STATE_DIR"] = str(root / "state" / "writer-lease")
    os.environ["EVERMATTER_DISABLE_EMBEDDINGS"] = "1"
    os.environ["EVERMATTER_DISABLE_QUERY_LOG"] = "1"
    os.environ["EVERMATTER_VAULT_PATH"] = str(root / "vault")
    sys.path.insert(0, str(Path(src).resolve()))
    import evermatter

    # An editable install's finder could still serve another tree; a run on the wrong code is worthless.
    assert Path(evermatter.__file__).resolve().is_relative_to(Path(src).resolve()), evermatter.__file__


def _collection(number: int) -> tuple[str, str, str]:
    """The id, path and manifest of one collection: "Depot stock", then others with the same fields."""
    if number == 0:
        return CID, PATH, MANIFEST
    cid, title = f"{CID[:-2]}{number:02d}", f"Harbour log {number}"
    return cid, PATH.replace("Depot Stock", title), MANIFEST.replace(CID, cid).replace(TITLE, title)


def _row(number: int, collection: int = 0) -> dict:
    """Fifty assets observed once a day each, so the natural key (day, asset) never repeats."""
    day = date(2020, 1, 1) + timedelta(days=number // ASSETS)
    note = f"check {number}"
    if number % 4000 == 7 and not collection:
        note += " zorblex"
    if number % 40 == 3:
        # Each of these words stands in few rows, and each row holds two of them.
        note += f" {HELD[number // 40 % len(HELD)]} {HELD[number // 7 % len(HELD)]}"
    return {"observed_on": day.isoformat(), "asset": f"sled-{number % ASSETS}",
            "state": ("in depot", "out", "repair")[number % 3], "note": note}


def build(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    vault = root / "vault"
    shutil.copytree(args.fixture, vault)
    _boot(args.src, root)
    from evermatter import context_catalogue as catalogue
    from evermatter import epistemic_graph, lexstore, state_migration, working_set_index
    from evermatter.collection_store import connection
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance.principal import owner_principal, request_scope

    authority = state_migration.assert_offline_migration_authority(source="records recall benchmark")
    state_migration.migrate_vault_state_offline(vault, authority=authority)
    state_migration.reset_state_resolution_cache_for_tests()
    state_migration.require_vault_state_ready(vault)
    (vault / EVIDENCE).parent.mkdir(parents=True, exist_ok=True)
    (vault / EVIDENCE).write_text("---\ntype: evidence\n---\n\nInvented depot checks.\n")
    started = time.perf_counter()
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle, \
            request_scope(owner_principal()):
        store = CollectionWriter(vault, handle)
        for number in range(args.collections):
            cid, path, manifest = _collection(number)
            store.create_collection(path, manifest, why="bench", scaffold=False)
            guard = store.inspect_collection(cid)["lifecycle_guards"]["expected_container_hash"]
            for start in range(0, args.rows, BATCH):
                rows = [{"item": _row(n, number)} for n in range(start, min(start + BATCH, args.rows))]
                result = store.bulk_upsert_records(cid, rows=rows, why="bench", expected_container_hash=guard, source=EVIDENCE)
                assert result["committed"], result["rows"][:1]
                guard = result["after_container_hash"]
            store.backfill_derived(cid, limit=BATCH)
            while handle.connection.execute(
                    "SELECT 1 FROM item_reference_state WHERE collection_id=? AND ready=0", (cid,)).fetchone():
                store.backfill_derived(cid, limit=BATCH)
        # The serving store thread installs the manifest and views in the vault; here it runs to completion.
        for _ in range(1000):
            if not handle.connection.execute("SELECT 1 FROM projection_state WHERE state='pending' LIMIT 1").fetchone():
                break
            store.reconcile_views(limit=1024, pending_only=True)
        assert (vault / PATH).is_file(), "the collection's manifest was never installed in the vault"
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    working_set_index.WorkingSetIndex(vault).rebuild()
    catalogue.ContextCatalogue(vault).rebuild()
    lexstore.ensure_fresh(vault)
    print(json.dumps({"rows": args.rows, "build_s": round(time.perf_counter() - started, 1)}), flush=True)
    os._exit(0)


def _index_words(vault: Path) -> dict | None:
    """Build the index of the words in rows, where the release under test has one, and say what that cost."""
    try:
        from evermatter import record_word_index
    except ImportError:
        return None
    from evermatter.collection_store import runtime

    # The lookup is off by default, and this arm measures it.
    os.environ["EVERMATTER_RECALL_RECORD_WORDS"] = "on"
    # This process holds the store by its own writer, not by a service lease.
    runtime.admitted = lambda _root: True
    seconds = []
    for _ in range(2):
        began = time.perf_counter()
        assert record_word_index.run_pass(vault), "the word index was not built"
        seconds.append(round(time.perf_counter() - began, 3))
    return {"pass_s": seconds[0], "idle_pass_s": seconds[1], "bytes": record_word_index.sidecar_path(vault).stat().st_size}


def measure(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    vault = root / "vault"
    _boot(args.src, root)
    from evermatter import (
        call_spans,
        commands,
        context_views,
        freshness,
        records_digest,
        semantic_contract,
    )
    from evermatter import working_set_runtime as runtime
    from evermatter.collection_store import connection, preview
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.vault import walk_vault_md
    from evermatter.writer_lease import invoke_command

    # A running service seeds its watcher and publishes the corpus generation before it serves; so does each round.
    freshness.seed(vault, "vault", ((str(found), freshness.stat_signature(found)) for found in walk_vault_md(vault)))
    semantic_contract.build_corpus_context(vault)
    word_index = _index_words(vault)
    recall = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
    spans: dict[str, float] = {}
    inside: list[int] = []
    in_block = [False]
    span, attached = call_spans.span, context_views.count_attached

    @contextlib.contextmanager
    def timed_span(name, fields=None, **more):
        began, in_block[0] = time.perf_counter(), in_block[0] or name == records_digest.SPAN
        try:
            with span(name, fields, **more) as body:
                yield body
        finally:
            spans[name] = spans.get(name, 0.0) + (time.perf_counter() - began) * 1e3
            if name == records_digest.SPAN:
                in_block[0] = False

    def counted(packet, chars):
        if in_block[0]:
            inside.append(chars)
        return attached(packet, chars)

    call_spans.span, context_views.count_attached = timed_span, counted

    def recall_once(turn: str) -> dict:
        spans.clear()
        inside.clear()
        # A warm process with no cached packet: every sample builds its packet, as a new turn does.
        runtime.reset_caches_for_tests(packets_only=True)
        began = time.perf_counter()
        packet = invoke_command(recall, vault, turn=turn)
        elapsed = (time.perf_counter() - began) * 1e3
        block = packet.get("records")
        size = len('"records":,') + len(json.dumps(block, ensure_ascii=False, separators=(",", ":"))) if block else 0
        # The block's size less what it charged to `used_chars` is what it was charged outside that count.
        outside = size - sum(inside) if block else 0
        used = int(packet.get("budget", {}).get("used_chars") or 0)
        sent = {key: value for key, value in packet.items() if key != "timings"}
        entry = next((each for each in (block or {}).get("entries", []) if (each.get("collection") or {}).get("title") == TITLE), None)
        block_ms, links_ms = spans.get(records_digest.SPAN, 0.0), spans.get("activation.records_links", 0.0)
        # Head finds the collections a lead links to in a span of its own; the block's cost is both spans together.
        return {"ms": elapsed, "records_ms": block_ms, "links_ms": links_ms, "block_ms": block_ms + links_ms,
                "words": (packet.get("generation") or {}).get("record_words"),
                "used_chars": used, "charged_chars": used + outside,
                "records_chars": size,
                "packet_bytes": len(json.dumps(sent, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
                "entry": None if entry is None else {"state": entry.get("state"), "reached_by": entry.get("reached_by"),
                                                     "order": entry.get("order"), "rows": len(entry.get("rows") or []),
                                                     "changed": sum("changed" in row for row in entry.get("rows") or [])}}

    def query_once() -> dict:
        began = time.perf_counter()
        # The service serves a query from its store; here the process's own writer serves it, as the tests' does.
        with preview.preview_store(vault, handle):
            reply = commands.op_record_memory(vault, action="query", collection=PATH, query=QUERY)
        elapsed = (time.perf_counter() - began) * 1e3
        rows = reply.get("rows") or []
        return {"ms": elapsed, "rows": len(rows), "changed": sum("changed" in row for row in rows)}

    cases = {name: (lambda turn=turn: recall_once(turn)) for name, turn in TURNS.items()} | {"query_records": query_once}
    samples: dict[str, list[dict]] = {name: [] for name in cases}
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle, \
            request_scope(owner_principal()):
        for run in cases.values():
            run()  # warm-up, unmeasured
        # Cases alternate inside the round, so a load change on the host reaches every case alike.
        for _ in range(args.samples):
            for name, run in cases.items():
                samples[name].append(run())
    report = {"label": args.label, "rows": _rows(vault), "python": platform.python_version(),
              "sqlite": sqlite3.sqlite_version, "cpu_count": os.cpu_count(), "load": os.getloadavg(), "word_index": word_index, "cases": samples}
    Path(args.out).write_text(json.dumps(report) + "\n")
    os._exit(0)


def _queries(repo: Path) -> list[str]:
    """Every recall query in the committed query sets, in a fixed order, each once."""
    import ast

    import yaml

    found = list(TURNS.values())
    for name in ("queries.yaml", "queries_multilingual.yaml", "queries_multilingual_twins.yaml"):
        found += [entry["query"] for entry in yaml.safe_load((repo / "tests/golden" / name).read_text())]
    # The context-activation cases are Python data; their turns are the keyword string arguments of each case.
    tree = ast.parse((repo / "benchmarks/epistemic/corpora/context_activation.py").read_text())
    found += [node.value.value for node in ast.walk(tree) if isinstance(node, ast.keyword)
              and node.arg in ("turn", "reminder_turn") and isinstance(node.value, ast.Constant)
              and isinstance(node.value.value, str)]
    found += [case["query"] for case in json.loads((repo / "benchmarks/recall-latency/cases.json").read_text())]
    return list(dict.fromkeys(query for query in found if query.strip()))


def leads(args: argparse.Namespace) -> None:
    root = Path(args.root).resolve()
    vault = root / "vault"
    queries = _queries(Path(args.repo).resolve())
    _boot(args.src, root)
    from evermatter import commands, freshness, semantic_contract
    from evermatter import working_set_runtime as runtime
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.vault import walk_vault_md
    from evermatter.writer_lease import invoke_command

    freshness.seed(vault, "vault", ((str(found), freshness.stat_signature(found)) for found in walk_vault_md(vault)))
    semantic_contract.build_corpus_context(vault)
    recall = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
    served = {}
    with request_scope(owner_principal()):
        for query in queries:
            runtime.reset_caches_for_tests(packets_only=True)
            packet = invoke_command(recall, vault, turn=query)
            items = (packet.get("turn_slice") or {}).get("items") or []
            served[query] = {
                "abstained": bool(packet.get("abstained")),
                # The cited page leads, as recall lists them (`commands._packet_leads`), then the whole slice.
                "leads": [lead.get("ref") for lead in commands._packet_leads(packet)],
                "slice": [item.get("ref") for item in items if isinstance(item, dict)],
                "records": bool(packet.get("records")),
                "used_chars": int(packet.get("budget", {}).get("used_chars") or 0),
            }
    Path(args.out).write_text(json.dumps({"label": args.label, "queries": served}) + "\n")
    os._exit(0)


def compare_leads(args: argparse.Namespace) -> None:
    base = json.loads(Path(args.base).read_text())["queries"]
    head = json.loads(Path(args.head).read_text())["queries"]
    lost, moved, other = [], [], []
    for query, before in base.items():
        after = head.get(query)
        if after is None:
            other.append((query, "not run on head"))
            continue
        for part in ("leads", "slice"):
            gone = [ref for ref in before[part] if ref not in after[part]]
            kept = [ref for ref in after[part] if ref in before[part]]
            if gone:
                lost.append((query, part, gone, after["records"]))
            elif kept != before[part]:
                moved.append((query, part, before[part], after[part], after["records"]))
            elif after[part] != before[part]:
                other.append((query, f"{part} gained {[ref for ref in after[part] if ref not in before[part]]}"))
    with_leads = sum(bool(each["leads"]) for each in base.values())
    print(f"queries {len(base)}, with a page lead on base {with_leads}, leads on base {sum(len(each['leads']) for each in base.values())}")
    print(f"lost {len(lost)}, moved {len(moved)}, other {len(other)}")
    for row in lost + moved + other:
        print(row)


def _rows(vault: Path) -> int:
    from evermatter.collection_store import connection

    with contextlib.closing(sqlite3.connect(f"file:{connection.store_path(vault)}?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT count(*) FROM items WHERE collection_id=?", (CID,)).fetchone()[0]


def _p(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[int(share * (len(ordered) - 1) + 0.5)]


def _arm(files: list[str], rows: int) -> dict:
    rounds = [json.loads(Path(name).read_text()) for name in files]
    rounds = [each for each in rounds if each["rows"] == rows]
    out: dict = {"rounds": len(rounds), "load": [round(each["load"][0], 1) for each in rounds]}
    for case in rounds[0]["cases"]:
        for metric in ("ms", "block_ms", "records_ms", "links_ms"):
            if metric not in rounds[0]["cases"][case][0]:
                continue
            pooled = [sample[metric] for each in rounds for sample in each["cases"][case]]
            per_round = [_p([sample[metric] for sample in each["cases"][case]], 0.95) for each in rounds]
            middle = statistics.median(per_round)
            out[(case, metric)] = {"p50": _p(pooled, 0.5), "p95": _p(pooled, 0.95), "n": len(pooled),
                                   "spread": (max(per_round) - min(per_round)) / middle if middle else 0.0}
        for metric in ("used_chars", "charged_chars", "records_chars", "packet_bytes", "rows", "changed"):
            values = {sample[metric] for each in rounds for sample in each["cases"][case] if metric in sample}
            if values:
                out[(case, metric)] = sorted(values)
        entries = {json.dumps(sample.get("entry"), sort_keys=True) for each in rounds for sample in each["cases"][case]}
        out[(case, "entry")] = sorted(entries)
    return out


def compare(args: argparse.Namespace) -> None:
    sizes = sorted({json.loads(Path(name).read_text())["rows"] for name in args.base + args.head})
    for rows in sizes:
        base, head = _arm(args.base, rows), _arm(args.head, rows)
        print(f"\n### {rows:,} rows (base rounds {base['rounds']}, head rounds {head['rounds']}; "
              f"1-minute load per round, base {base['load']}, head {head['load']})\n")
        print("| Case | Metric | Base p50 | Base p95 | Base spread | Head p50 | Head p95 | Head spread | p95 change "
              "| Threshold | Verdict |")
        print("|---|---|---|---|---|---|---|---|---|---|---|")
        for key, stats in head.items():
            if not isinstance(key, tuple) or not isinstance(stats, dict):
                continue
            before = base.get(key)
            if before is None:
                print(f"| {key[0]} | {key[1]} | absent | | | {stats['p50']:.1f} | {stats['p95']:.1f} | "
                      f"{stats['spread']:.0%} | | | new on head |")
                continue
            change = stats["p95"] / before["p95"] - 1 if before["p95"] else 0.0
            threshold = max(0.05, before["spread"], stats["spread"])
            verdict = "slower" if change > threshold else "faster" if change < -threshold else "within noise"
            print(f"| {key[0]} | {key[1]} | {before['p50']:.1f} | {before['p95']:.1f} | {before['spread']:.0%} | "
                  f"{stats['p50']:.1f} | {stats['p95']:.1f} | {stats['spread']:.0%} | {change:+.1%} | "
                  f"{threshold:.0%} | {verdict} |")
        print("\n| Case | Measure | Base | Head |\n|---|---|---|---|")
        for key, values in head.items():
            if isinstance(key, tuple) and isinstance(values, list):
                print(f"| {key[0]} | {key[1]} | {base.get(key)} | {values} |")


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="mode", required=True)
    built = commands.add_parser("build")
    built.add_argument("--src", required=True)
    built.add_argument("--fixture", required=True)
    built.add_argument("--root", required=True)
    built.add_argument("--rows", type=int, required=True)
    built.add_argument("--collections", type=int, default=1)
    timed = commands.add_parser("measure")
    timed.add_argument("--src", required=True)
    timed.add_argument("--root", required=True)
    timed.add_argument("--label", required=True)
    timed.add_argument("--samples", type=int, default=15)
    timed.add_argument("--out", required=True)
    joined = commands.add_parser("compare")
    joined.add_argument("--base", nargs="+", required=True)
    joined.add_argument("--head", nargs="+", required=True)
    listed = commands.add_parser("leads")
    listed.add_argument("--src", required=True)
    listed.add_argument("--root", required=True)
    listed.add_argument("--repo", required=True)
    listed.add_argument("--label", required=True)
    listed.add_argument("--out", required=True)
    paired = commands.add_parser("compare-leads")
    paired.add_argument("--base", required=True)
    paired.add_argument("--head", required=True)
    args = parser.parse_args()
    {"build": build, "measure": measure, "compare": compare, "leads": leads, "compare-leads": compare_leads}[args.mode](args)


if __name__ == "__main__":
    main()

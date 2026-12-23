"""What stands behind a difference that the recall hunt finds: which words each side counts, and whether a new engine
answers like the one that followed every change."""

import asyncio
import os
import random
import sqlite3
import subprocess
import time
from collections import Counter

import pytest
import test_recall_hunt as hunted
from test_recall_hunt import (  # noqa: F401
    FIRST_NOTE,
    Tally,
    Vault,
    built_engine,
    call,
    coordinator_url,
    engine,
    packets,
    release,
    runtime_dir,
    serving,
    store_vault,
)
from test_recall_parity import at_one_time, difference, engine_recall

from evermatter import init, kbdir, lexstore, read_engine_client, readiness, working_set_resolve
from evermatter.collection_store import capability, connection

counted: dict = {}
asked: list[str] = []


def told_words() -> list[str]:
    """How Python's figures differ from a count of the same snapshot's rows."""
    if not counted:
        return ["Python ranked by the text index"]
    lines = [f"{key}: {value}" for key, value in counted.items() if key != "text"]
    return lines


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_what_stands_behind_a_difference(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    seed = int(os.environ["EVERMATTER_HUNT_SEED"])
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.ROOT)
    real_statistics = lexstore.LexicalStore._admitted_corpus_statistics
    real_ranked = lexstore.LexicalStore._bm25_query
    real_carried = lexstore.LexicalStore.carry_term_statistics
    real_compared = hunted.compared

    def statistics(self, conn, scope, admitted):
        entry, generation = real_statistics(self, conn, scope, admitted)
        pages = lexstore.lexical_source(conn, "pages")
        rows = dict(conn.execute(f"SELECT p.path, fts.stemmed FROM fts CROSS JOIN {pages} p ON p.rowid = fts.rowid WHERE p.in_kb = 1"))
        every = {path for (path,) in conn.execute(f"SELECT p.path FROM {pages} p WHERE p.in_kb = 1")}
        raw = {path for path in rows if path.split("/")[0] in ("Sources", "Evidence")}
        frequency = Counter(word for path, text in rows.items() if path in admitted for word in set(text.split()))
        theirs = dict(entry.statistics.document_frequency)
        lengths = {path: len(rows[path].split()) for path in rows if path in admitted}
        theirs_long = dict(zip(entry.postings._paths, map(int, entry.postings._lengths), strict=True))
        counted.clear()
        counted.update({
            "scope": scope, "pages": (entry.statistics.pages, len(rows), len(every), len(admitted)),
            "not admitted": sorted(set(rows) - admitted - raw)[:9], "admitted raw": sorted(admitted & raw)[:9],
            "admitted without a row": sorted(admitted - set(rows))[:9],
            "words": {word: (theirs.get(word), frequency.get(word)) for word in sorted(set(theirs) | set(frequency))
                      if theirs.get(word) != frequency.get(word)},
            "average": (entry.statistics.average_length, sum(lengths.values()) / max(len(lengths), 1)),
            "lengths": {path: (theirs_long.get(path), size) for path, size in lengths.items() if theirs_long.get(path) != size},
        })
        return entry, generation

    def ranked(self, conn, tokens, k, scope, *args, **options):
        found = real_ranked(self, conn, tokens, k, scope, *args, **options)
        asked.append(f"HITS {' '.join(tokens)}: " + ", ".join(f"{path} {score:.4f}" for path, score in found))
        return found

    def carried(self, stems, **options):
        found = real_carried(self, stems, **options)
        asked.append(f"carried {stems[:20]}: {found.value[0] if found.value else found}, {found.value[1] if found.value else ''}")
        return found

    async def compared(client, engine_client, root, packets, args):  # noqa: F811
        counted.clear()
        asked.clear()
        packet, served, took = await real_compared(client, engine_client, root, packets, args)
        if served is None:
            return packet, served, took
        if served.status != "served":
            if served.reason == "units_behind" and not told["behind"]:
                told["behind"] = 1
                with sqlite3.connect(f"file:{told['store']}?mode=ro", uri=True) as conn:
                    print("BEHIND", args["turn"][:60], conn.execute(
                        "SELECT p.path, json_extract(p.structure_json, '$.structural_complete'), s.path IS NULL, p.content_hash = s.sha256, "
                        "substr(s.sha256, 1, 8), substr(json_extract(p.structure_json, '$.parent_source_hash'), 1, 8) "
                        "FROM pages p LEFT JOIN store_pages s ON s.path = p.path "
                        "WHERE s.sha256 IS NOT json_extract(p.structure_json, '$.parent_source_hash')").fetchall(), flush=True)
                    print("QUEUE", conn.execute("SELECT * FROM store_derivation_queue").fetchall(), flush=True)
            return packet, served, took
        found = difference(packet, at_one_time(packet, served.reply))
        if found and str(args["turn"]) not in told["seen"]:
            told["seen"].add(str(args["turn"]))
            theirs = list(asked)
            again, _, _ = await real_compared(client, engine_client, root, packets, args)
            changed = difference(packet, at_one_time(packet, again)) if again else "no packet"
            fresh, ours = await asyncio.to_thread(asked_again, engine, root, args)
            print("DIFFERENCE", {name: str(value)[:80] for name, value in args.items()}, flush=True)
            print("  Python again:", "the same" if not changed else "like the engine" if not difference(
                again, at_one_time(again, served.reply)) else "another answer", flush=True)
            print("  a new engine:", fresh.status, fresh.reason, "like Python" if fresh.status == "served" and not difference(
                packet, at_one_time(packet, fresh.reply)) else "another", flush=True)
            for line in told_words():
                print("  " + line[:300], flush=True)
            for side, lines, others in (("python", theirs, ours), ("engine", ours, theirs)):
                for line in dict.fromkeys(line for line in lines if line not in others):
                    print(f"  only {side}: {line[:1500]}", flush=True)
            for line in found.splitlines()[:140]:
                print("  | " + line[:160], flush=True)
        return packet, served, took

    real_reached = working_set_resolve.candidates_for

    def reached(analysis, rows, **options):
        out = real_reached(analysis, rows, **options)
        counts = options.get("term_anchor_counts") or {}
        asked.append(f"CALL rows {len(rows)} words {' '.join(analysis.tokens)}")
        asked.append("FOUND " + "|".join(sorted(options.get("retrieval_paths") or ())))
        asked.append("USED " + "|".join(sorted(options.get("used_paths") or ())))
        for item in out:
            shared = ",".join(f"{word}=Some({counts[word]})" if word in counts else f"{word}=None" for word in sorted(item.name_contact))
            asked.append(f"ANCHOR {item.path} {item.title} [{','.join(sorted(item.evidence))}] <{shared}>")
        return out

    told = {"behind": 0, "store": None, "seen": set()}
    monkeypatch.setattr(working_set_resolve, "candidates_for", reached)
    monkeypatch.setattr(lexstore.LexicalStore, "_admitted_corpus_statistics", statistics)
    monkeypatch.setattr(lexstore.LexicalStore, "_bm25_query", ranked)
    monkeypatch.setattr(lexstore.LexicalStore, "carry_term_statistics", carried)
    monkeypatch.setattr(hunted, "compared", compared)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        engine_client = read_engine_client.ReadEngineClient(engine[1])
        engine_client.reopen_store(1)
        told["store"] = connection.store_path(root)

        async def scenario() -> None:
            async with serving() as client:
                await call(client, "create_note", FIRST_NOTE)
                await hunted.hunt(client, engine_client, root, packets, Vault(random.Random(seed), False), Tally(),
                                  time.monotonic() + 700, rounds=6, turns=40)

        readiness.reset()
        try:
            asyncio.run(scenario())
        finally:
            readiness.reset()


def asked_again(engine, root, args):  # noqa: F811
    """The reply of a new engine, and what it says about its candidates and hits."""
    process, path = engine
    second, told = path.with_name("second.sock"), path.with_name("told.txt")
    second.unlink(missing_ok=True)
    command = [str(second) if str(part) == str(path) else part for part in process.args]
    with told.open("wb") as out:
        other = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=out, env={**os.environ, "EVERMATTER_TOLD": "1"})
        try:
            while not second.exists():
                time.sleep(0.01)
            client = read_engine_client.ReadEngineClient(second)
            client.reopen_store(1)
            for _ in range(40):
                told.write_bytes(b"")
                reply = engine_recall(client, root, args)
                if reply.reason != "warming":
                    break
                time.sleep(0.1)
        finally:
            other.stdin.close()
            other.wait(timeout=60)
    lines = told.read_bytes().replace(b"\0", b"").decode().splitlines()
    return reply, [line.removeprefix("TOLD ") for line in lines if line.startswith("TOLD ")]

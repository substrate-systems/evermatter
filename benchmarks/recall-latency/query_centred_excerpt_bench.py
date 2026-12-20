"""Warm, model-free activation on the search reference workload.

The latency workflow runs this instrument in each revision's tests directory.
The revision supplies the real command, isolated vault fixture, and indexes.
"""

from __future__ import annotations

import hashlib
import json
import os
import statistics
import time
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import _built
from test_latency_gate import _p95

from evermatter import commands, lexstore
from evermatter.governance import principal
from scripts.synth_vault import gen_reference_vault, reference_source


def test_warm_leads(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[1]
    assert Path(commands.__file__).resolve().is_relative_to(root / "src")
    directory = root / "benchmarks/recall-latency"
    profile = json.loads((directory / "profile.json").read_text())
    words, _ = reference_source(profile, directory)
    # The search fixture includes an admission policy. Owner activation needs the same pages
    # in an empty-policy vault to exercise the shipped task lane.
    generated = vault.parent / "generated"
    generated.mkdir()
    with principal.library_scope():
        paths = gen_reference_vault(generated, profile, words)
    for path in paths:
        destination = vault / path
        destination.parent.mkdir(exist_ok=True, parents=True)
        (generated / path).rename(destination)
    # Each query names a distinct reference in a page body. General prose alone can fill
    # every available character with routes before the optional excerpt path runs.
    cases = json.loads((directory / "cases.json").read_text())
    count = sum(case["series"] == "keyword" for case in cases)
    turns = []
    for i in range(count):
        reference = f"quaypermit{i:05d}"
        path = vault / paths[i * len(paths) // count]
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"\nThe harbour renewed {reference} for the winter rotation.\n")
        turns.append(reference)
    corpus = hashlib.sha256()
    for path in paths:
        corpus.update(path.encode())
        corpus.update((vault / path).read_bytes())
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _activate(vault, turn=turns[-1], max_chars=8000)
    samples = []
    for turn in turns:
        start = time.perf_counter()
        packet = _activate(vault, turn=turn, max_chars=8000)
        elapsed = (time.perf_counter() - start) * 1000
        task = packet["task_context"]
        leads = task["candidates"]
        samples.append({
            "ms": round(elapsed, 3),
            "state": task["state"],
            "leads": [lead["source_ref"] for lead in leads],
            "matching_excerpts": sum(turn in lead.get("excerpt", "") for lead in leads),
        })

    times = [sample["ms"] for sample in samples]
    report = {
        "commit": os.environ["MEASURE_COMMIT"],
        "corpus": corpus.hexdigest(),
        "turns": hashlib.sha256(json.dumps(turns).encode()).hexdigest(),
        "samples": samples,
        "p50_ms": statistics.median(times),
        "p95_ms": _p95(times),
    }
    output = Path(os.environ["MEASURE_OUTPUT"])
    output.write_text(json.dumps(report, indent=2))
    print(report["commit"], report["p50_ms"], report["p95_ms"], flush=True)
    assert all(sample["leads"] for sample in samples), "activation omitted leads"
    assert all(sample["state"] == "ready" for sample in samples), "incomplete task context"
    if output.name == "head.json":
        base = json.loads(output.with_name("base.json").read_text())
        assert (report["corpus"], report["turns"]) == (base["corpus"], base["turns"])
        assert [s["leads"] for s in samples] == [s["leads"] for s in base["samples"]]
        assert all(sample["matching_excerpts"] for sample in samples), "activation omitted excerpts"

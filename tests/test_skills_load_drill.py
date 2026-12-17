"""Opt-in library measurements for the skills extension. Keep the report private."""

import json
import os
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import commands, context_catalogue, skill_files, skills_extension
from evermatter.governance import principal
from evermatter.latency_watch import nearest_rank
from evermatter.vault_store import read, write
from evermatter.writer_lease import invoke_command

SUPPORTING_FILES = ("steps.md", "notes.md", "checklist.md")


def skill_pages():
    for index in range(2 * skills_extension.PAGE_SIZE):
        name = f"example-{index:03d}"
        folder = f"Knowledge Base/Skills/{name}"
        body = f"---\nname: {name}\ndescription: Check the example.\n---\n\n1. Read the steps.\n"
        yield write.PagePut(f"{folder}/SKILL.md", body.encode())
        for file in SUPPORTING_FILES:
            yield write.PagePut(f"{folder}/{file}", f"# {Path(file).stem} for {name}\n".encode())


def timed(call, *args, **kwargs):
    wall, cpu = time.perf_counter(), time.process_time()
    answer = call(*args, **kwargs)
    return answer, {"wall_ms": (time.perf_counter() - wall) * 1000, "cpu_ms": (time.process_time() - cpu) * 1000}


def first_fetch(root, owner, concurrent):
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "activate_context")
    start = threading.Barrier(2 if concurrent else 1, timeout=30)

    def fetch():
        start.wait()
        before = time.perf_counter()
        packet = invoke_command(command, root, turn="", client="claude-code")
        after = time.perf_counter()
        assert packet["skills"]["state"] == "ready" and packet["skills"]["items"]
        return before, after

    def cold_list():
        start.wait()
        before = time.perf_counter()
        page = skills_extension.list_skills(root, owner, None)
        after = time.perf_counter()
        assert len(page["skills"]) == skills_extension.PAGE_SIZE
        return before, after

    if not concurrent:
        before, after = fetch()
        return {"first_fetch": {"wall_ms": (after - before) * 1000}}
    with ThreadPoolExecutor(max_workers=1) as pool:
        listing = pool.submit(cold_list)
        before, after = fetch()
        left, right = listing.result()
    # A barrier synchronises starts but cannot guarantee the scheduler ran both calls together.
    assert max(before, left) < min(after, right)
    return {"first_fetch_with_list": {"wall_ms": (after - before) * 1000}}


def sample(root, mode):
    source = Path(__file__).resolve().parents[1] / "src"
    assert Path(skills_extension.__file__).resolve().is_relative_to(source)
    owner = principal.owner_principal(surface="library")
    with principal.request_scope(owner):
        state, catalogue, stale = context_catalogue.ensure(root)
        assert catalogue is not None and state == skills_extension.READY and not stale
        catalogue.close()
        assert not skills_extension._OFFERS and not skills_extension._HELD
        if mode in ("solo", "concurrent"):
            return first_fetch(root, owner, mode == "concurrent")
        first, start = timed(skills_extension.list_skills, root, owner, None)
        if mode == "large":
            assert len(first["skills"]) == skills_extension.PAGE_SIZE
            assert len(first["skills"][0]["resources"]) == skill_files.SERVED_MAX_FILES
            return {"cold_large_folder": start}
        (offer,) = skills_extension._OFFERS.values()
        manifests = offer.served.copy()
        again, repeat = timed(skills_extension.list_skills, root, owner, None)
        (current,) = skills_extension._OFFERS.values()
        assert again == first and len(manifests) == skills_extension.PAGE_SIZE
        # A renewal can return identical bytes and even reuse manifests across offers.
        held = current is offer and all(
            entry is not None and current.served[name] is entry for name, entry in manifests.items()
        )
        assert current.served.keys() == manifests.keys()
        second, cold = timed(skills_extension.list_skills, root, owner, first["nextCursor"])
        (last,) = skills_extension._OFFERS.values()
        assert "nextCursor" not in second
        assert len(first["skills"]) == len(second["skills"]) == skills_extension.PAGE_SIZE
        entries = first["skills"] + second["skills"]
        assert len({entry["uri"] for entry in entries}) == len(entries)
        assert all(len(entry["resources"]) == 1 + len(SUPPORTING_FILES) for entry in entries)
        command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "read_memory")
        page, page_read = timed(invoke_command, command, root, path="Knowledge Base/Skills/example-000/SKILL.md")
        assert page.get("skill")
        entry = first["skills"][0]
        got, get_time = timed(skills_extension.get_skill, root, owner, entry["uri"])
        assert got["skill"] == entry
        read_file = skills_extension.read_skill_file
        name = entry["frontmatter"]["name"]
        skill, skill_read = timed(read_file, root, owner, name, "SKILL.md")
        steps, steps_read = timed(read_file, root, owner, name, SUPPORTING_FILES[0])
        assert name in skill.contents[0].content and name in steps.contents[0].content
        return {
            "first_list": start,
            "held_list" if held else "rebuilt_list": repeat,
            "cold_page" if last is current else "renewed_cold_page": cold,
            "skill_page_read": page_read,
            "skill_get": get_time,
            "skill_read": skill_read,
            "supporting_read": steps_read,
        }


@pytest.mark.skipif(not os.environ.get("EVERMATTER_SKILL_DRILL_REPORT"), reason="Explicit load drill")
@pytest.mark.timeout(7200)
def test_skills_load_drill(stored, writer):  # noqa: F811
    from test_context_catalogue import _built
    from test_vault_store_graph_readers import CLAIM, PAGES, commit_linked, judge_against_base

    from evermatter.request_latency_contract import load_contract

    target = load_contract().references["store-load-drill"]
    pages = int(os.environ.get("EVERMATTER_READERS_DRILL_PAGES", target["pages_min"]))
    links = int(os.environ.get("EVERMATTER_ADMISSION_DRILL_LINKS", min(pages // 2, target["hub_links_min"])))
    repeats = int(os.environ.get("EVERMATTER_ADMISSION_DRILL_REPEATS", "3"))
    assert 0 < links <= pages and repeats > 0
    reached = pages >= target["pages_min"] and links >= target["hub_links_min"]
    if os.environ.get("EVERMATTER_SKILL_DRILL_REQUIRE_TARGET") and not reached:
        pytest.fail("The generated page or hub link count falls below the store load target")
    puts = (write.PagePut(CLAIM, PAGES[CLAIM].encode()), *skill_pages())
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "skills-drill", puts=puts))
    commit_linked(writer, pages, hub_links=links, link_cycle_pages=pages)
    with read.request_snapshot(stored):
        _built(stored).close()
    assert commands.op_list_inbound_links(stored, target=CLAIM)["count"] == links

    def run(mode):
        child = subprocess.run(
            [sys.executable, __file__, str(stored), mode],
            capture_output=True, text=True, timeout=900,
            env={
                **os.environ,
                "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
                "EVERMATTER_ACTIVATION_PACKET": "maps",
            },
        )
        assert child.returncode == 0, child.stderr[-2000:]
        return json.loads(child.stdout.splitlines()[-1])

    samples = []
    for i in range(repeats):
        row = run("list")
        for mode in (("solo", "concurrent") if i % 2 == 0 else ("concurrent", "solo")):
            row.update(run(mode))
        samples.append(row)
    # Grow a folder only after the ordinary list samples, so their workload stays comparable.
    extra = tuple(
        write.PagePut(f"Knowledge Base/Skills/example-000/item-{i}.md", b"# Extra file\n")
        for i in range(skill_files.SERVED_MAX_FILES - 1 - len(SUPPORTING_FILES))
    )
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "skills-large-folder", puts=extra))
    with read.request_snapshot(stored):
        _built(stored).close()
    for row in samples:
        row.update(run("large"))

    def fetch_cell(name):
        times = [row[name]["wall_ms"] for row in samples]
        return {"cells": {"fetch": {
            "p50_ms": statistics.median(times), "min_ms": min(times), "bar": None,
        }}}

    comparison = judge_against_base(fetch_cell("first_fetch_with_list"), fetch_cell("first_fetch"))
    summary = {}
    for cell in sorted(set().union(*samples)):
        times = sorted(row[cell]["wall_ms"] for row in samples if cell in row)
        summary[cell] = {"samples": len(times), "p95_wall_ms": nearest_rank(times, 95)}
    report = {
        "pages": pages, "hub_links": links, "skills": 2 * skills_extension.PAGE_SIZE,
        "target_reached": reached, "summary": summary, "samples": samples,
        "first_fetch_comparison": comparison["fetch"]["acceptance"],
    }
    Path(os.environ["EVERMATTER_SKILL_DRILL_REPORT"]).write_text(json.dumps(report, indent=2))
    if any("held_list" not in row or "cold_page" not in row for row in samples):
        pytest.fail("Offer changed during sampling. See the separate measurements in the private report.")


if __name__ == "__main__":
    print(json.dumps(sample(Path(sys.argv[1]), sys.argv[2])))

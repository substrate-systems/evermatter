"""Compare the recall packet and its caller's size and detail projections.

Run with `PYTHONPATH=tests uv run python -m pytest -p conftest -s native/test_equal_recall_size.py`.
RECALL_SIZE_SEED and RECALL_SIZE_DRAWS extend the sweep without changing the CI cases.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from collections import Counter

import pytest
from test_read_page_parity import coordinator_url  # noqa: F401
from test_recall_parity import (
    NOTES,
    call,
    engine_asked,
    indexed,
    seed,
    serving,
    settled,
    unread,
    warmed,
)
from test_recall_units_parity import (
    at_one_time,
    built_engine,  # noqa: F401
    difference,
    engine,  # noqa: F401
    page,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    vault_root,  # noqa: F401
)

from evermatter import (
    capture_carrier,
    command_surface,
    commands,
    due_state,
    episode_nudge,
    read_engine_client,
    readiness,
    recall_delivery,
    recall_fit,
    recall_summary,
    working_set,
)
from evermatter.governance.principal import owner_principal, request_scope

pytestmark = pytest.mark.timeout(550)

DETAILS = (None, "compact", "full")
TOPIC = "Varnemere spindle"


def invented_store(rng, count):
    """Fill competing lanes so reducing the budget can remove more than one kind of material."""
    pages = {}
    for number in range(count):
        title = f"{TOPIC} {number:02}"
        line = f'The café log calls setting {number} "steady" at spindle station {number}.'
        body = (
            f"## Summary\n\n{line} {'The wheel turns under load. ' * rng.randrange(1, 10)}\n\n"
            f"- [decision] {line} ^setting\n"
            f"- [preference] Keep the spindle on shelf {number}. ^shelf\n"
        )
        pages.update(page(title, "type: insight\nstatus: active\nupdated: 2026-03-01\n", body))
    if count > 1:
        pages.update(page("Varnemere workshop habits", "type: insight\nstatus: active\nstance: true\n",
                          "- [rule] Count the spindles before shutting the cabinet. ^count\n"))
        for number in range(count // 2):
            name = f"varnemere-check-{number}"
            description = "Check a spare spindle before its first run. " * rng.randrange(1, 8)
            pages[f"Knowledge Base/Skills/{name}/SKILL.md"] = (
                f"---\ntype: procedure\nstatus: active\nname: {name}\n"
                f"description: {description.strip()}\n---\n\n# {name}\n\nTurn it by hand.\n"
            )
    return pages


def requests(rng, draws):
    boundaries = (None, 499, 500, 501, 2499, 2500, 2501, 5999, 6000, 6001, 7999, 8000, 8001)
    sizes = [(limit, detail) for limit in boundaries for detail in DETAILS]
    sizes.extend((rng.randint(500, 8000), rng.choice(DETAILS)) for _ in range(draws))
    for limit, detail in sizes:
        arguments = {"turn": TOPIC}
        if limit is not None:
            arguments["max_chars"] = limit
        if detail is not None:
            arguments["response_detail"] = detail
        yield arguments


def projected(root, packet, arguments):
    detail = arguments.get("response_detail", "compact")
    if detail == "full":
        return command_surface.with_store_block(recall_summary.project(packet, detail), root)
    limit = working_set.clamp_budget(arguments.get("max_chars"))
    policy_in_full = "capture_policy" in packet
    packet = capture_carrier.with_owed(packet, root, None, purpose=None)
    appended = command_surface.with_store_block({}, root)
    fitted = recall_fit.fit(
        packet, appended, limit, turn=arguments["turn"],
        opens=lambda: recall_fit.refs_that_open(root, packet, None),
        grows=limit < working_set.MAX_BUDGET_CHARS, policy_in_full=policy_in_full, **recall_fit.bounds(root),
    )
    if fitted is None:
        return None
    assert recall_fit.text_chars(fitted.reply) <= limit
    return fitted.reply


def compare(engine_client, root, arguments):
    for _ in range(8):
        episode_nudge.reset_state()
        # The two reads must consult the same state, including what was already delivered.
        with recall_delivery.held():
            python = commands.op_activate_context(root, **arguments)
        if "request_budget" in python:
            continue
        # Python is asked below the connector here, so the engine gets the same arguments.
        rust = engine_asked(engine_client, root, arguments)
        if rust.reason == "warming" or rust.served and unread(python) - unread(rust.reply):
            time.sleep(0.1)
            continue
        assert rust.served or rust.reason, (arguments, rust)
        return python, rust
    raise AssertionError(f"the recall did not settle: {arguments}")


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("count", (0, 2, 12))
def test_recall_size_and_detail_match_python(vault_root, engine, count, monkeypatch):  # noqa: F811
    # The engine needs the worker's resident corpus before it can cite a lead.
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    seed_value = int(os.environ.get("RECALL_SIZE_SEED", "19761"))
    draws = int(os.environ.get("RECALL_SIZE_DRAWS", "8"))
    rng = random.Random(seed_value + count)
    pages = invented_store(rng, count)
    handed = Counter()
    coverage = Counter()
    wrong = []

    async def scenario():
        engine_client = read_engine_client.ReadEngineClient(engine[1])
        engine_client.reopen_store(1)
        async with serving() as client:
            # The public write opens the pending-recall index that the engine requires even for a miss.
            await call(client, "create_note", {
                "title": "Glethwick gauge", "type": "insight", "unlinked_reason": "standalone",
                "content": "## Observations\n\n- [finding] The gauge measures the gap between the stops.",
            })
            saved = await asyncio.to_thread(seed, vault_root, pages)
            await settled(vault_root, [*saved, f"{NOTES}/Glethwick gauge.md"])
            await asyncio.to_thread(due_state.reconcile, vault_root)
            await asyncio.to_thread(indexed, vault_root)
            await asyncio.to_thread(warmed, vault_root)
            for arguments in requests(rng, draws):
                python, rust = await asyncio.to_thread(compare, engine_client, vault_root, arguments)
                if not rust.served:
                    handed[rust.reason] += 1
                    continue
                actual = at_one_time(python, rust.reply)
                expected_reply = projected(vault_root, python, arguments)
                actual_reply = projected(vault_root, actual, arguments)
                coverage["served"] += 1
                if expected_reply is None:
                    coverage["needs room"] += 1
                elif expected_reply.get("omitted"):
                    coverage["fitted with omissions"] += 1
                if found := difference(expected_reply, actual_reply) or difference(python, actual):
                    wrong.append(f"{arguments!r}\n{found}")
                    if len(wrong) == 1:
                        print(wrong[0], flush=True)

    readiness.reset()
    try:
        with request_scope(owner_principal(surface="mcp")):
            asyncio.run(scenario())
    finally:
        readiness.reset()
    print(f"seed {seed_value}, {count} pages: {dict(coverage)}, handed back {dict(handed)}, "
          f"{len(wrong)} differences")
    assert coverage["served"], handed
    assert not wrong, "\n".join(wrong[:4])

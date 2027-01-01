"""Compare complete recalls over conversations of two to six turns.

Run with ``PYTHONPATH=tests uv run python -m pytest -s -p conftest native/test_equal_recall_turns.py``.
``RECALL_TURNS_SEED`` and ``RECALL_TURNS_SESSIONS`` select another draw and its size.
"""

from __future__ import annotations

import asyncio
import os
import random
from collections import Counter

import pytest

from test_recall_conversation_parity import (  # noqa: F401
    at_one_time,
    built_engine,
    call,
    difference,
    engine,
    engine_recall,
    packets,
    release,
    runtime_dir,
    said,
    same_parts,
    vault_root,
)
from test_recall_parity import loopback_coordinator, unread, warmed

from evermatter import episode_nudge

# The service write creates the pending-recall index that proves the batch is visible.
SETUP = ("create_note", {
    "title": "Brelwick bell inspection",
    "type": "insight",
    "unlinked_reason": "standalone",
    "content": "## Observations\n- [finding] The clapper swings freely #inspection",
})


@pytest.fixture
def coordinator_url(tmp_path):
    with loopback_coordinator(tmp_path) as url:
        yield url


def invented_store(rng):
    pages, titles = {}, []
    for number in range(rng.randint(3, 5)):
        title = f"Velun{rng.randrange(100, 999)}-{number} spillgate"
        path = f"Knowledge Base/Systems/{title}.md"
        pages[path] = (
            f"---\ntype: note\nstatus: active\nupdated: 2026-09-{number + 1:02d}\n---\n\n"
            f"# {title}\n\n## Summary\n\nThe gate opens {rng.randint(2, 20)} minutes after the bell.\n"
        )
        titles.append(title)
    return pages, titles


def follow_up(rng, mode, subject, other, recent, refs, token):
    if mode == 0:
        args = said(f"Show me {subject} again.", *recent)
    elif mode == 1:
        args = said("Review that one." if rng.random() < 0.75 else "Continue.", *recent)
    elif mode == 2:
        args = said(f"What about {other}?", *recent)
        subject = other
    elif mode == 3:
        args = said("What was decided?", *recent, focus=other)
        args["trigger"] = "task_refresh"
        subject = other
    else:
        args = said("spillgate", *recent)
    if refs and (mode == 4 or rng.random() < 0.5):
        args["conversation"]["refs"] = refs
    if token and (mode == 0 or rng.random() < 0.75):
        args["continuity"] = token
    return args, subject


@pytest.mark.timeout(550)
@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("store", range(2))
def test_recall_replies_agree_across_turns(vault_root, engine, tmp_path, packets, store):  # noqa: F811
    seed = int(os.environ.get("RECALL_TURNS_SEED", "19761"))
    sessions = int(os.environ.get("RECALL_TURNS_SESSIONS", "10"))
    pages, titles = invented_store(random.Random(f"{seed}:{store}"))
    handed = Counter()
    served = 0
    wrong = []

    async def python_recall(client, args):
        for _ in range(10):
            packets.clear()
            episode_nudge.reset_state()
            await call(client, "recall_context", args)
            [kept] = packets
            packet = kept["packet"]
            if "request_budget" not in packet and not unread(packet):
                return packet
            await asyncio.to_thread(warmed, vault_root)
        pytest.fail(f"Python did not complete the recall: {args!r}\n{packet!r}")

    async def play(client, engine_client):
        nonlocal served
        for session in range(sessions):
            rng = random.Random(f"{seed}:{store}:{session}")
            subject = rng.choice(titles)
            turn = f"Show me {subject}."
            packet = await python_recall(client, {"turn": turn, "response_detail": "full"})
            recent = [f"u {turn}"]
            refs = []
            for step in range(1, 2 + session % 5):
                shown = [item["ref"] for item in packet["turn_slice"]["items"] if item.get("ref")]
                refs = list(dict.fromkeys([*refs, *shown]))
                if step == 1:
                    assert refs and packet.get("continuity"), (turn, packet)
                if refs and len(recent) < 5 and rng.random() < 0.5:
                    recent.append(f"a I showed {subject}.")
                other = rng.choice([title for title in titles if title != subject])
                mode = (session // 5 + store + step - 1) % 5
                args, subject = follow_up(rng, mode, subject, other, recent[-5:], refs, packet.get("continuity"))
                args["response_detail"] = "full"
                packet = await python_recall(client, args)
                reply = await asyncio.to_thread(engine_recall, engine_client, vault_root, args)
                if reply.served:
                    served += 1
                    if found := difference(packet, at_one_time(packet, reply.reply)):
                        wrong.append(f"seed {seed}, store {store}, session {session}, turn {step + 1}: {args!r}\n{found}")
                else:
                    assert reply.reason, reply
                    handed[reply.reason] += 1
                recent.append(f"u {args['turn']}")

    same_parts(vault_root, engine, tmp_path, packets, pages, (), files=True, steps=(SETUP,), then=play)
    print(f"seed {seed}, store {store}: {served + handed.total()} requests, "
          f"{served - len(wrong)} equal, {len(wrong)} different, handed back {dict(sorted(handed.items()))}")
    assert served, handed
    assert not wrong, "\n".join(wrong[:5])

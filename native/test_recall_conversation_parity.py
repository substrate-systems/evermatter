"""Compare the recalls that a conversation takes part in with Python's: its focus, its earlier messages and its refs.

``PYTHONPATH=tests pytest -p conftest native/test_recall_conversation_parity.py`` runs it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_recall_parity import (  # noqa: E402
    LOOSE,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    vault_root,  # noqa: F401
)

pytestmark = pytest.mark.timeout(550)


def said(turn: str, *recent: str, **conversation) -> dict:
    """A recall of ``turn`` after these messages. Each starts with the letter of who wrote it."""
    messages = [{"role": {"u": "user", "a": "assistant"}[text[0]], "text": text[2:]} for text in recent]
    return {"turn": turn, "conversation": {**conversation, **({"recent": messages} if messages else {})}}


def refreshed(turn: str, *recent: str, **conversation) -> dict:
    """The same, asked by an agent whose focus is a new subject in the same turn."""
    return {**said(turn, *recent, **conversation), "trigger": "task_refresh"}


#: The turns, each with whose words Python says reached its leads.
CASES = (
    # The focus reaches an anchor alone, together with the turn, and beside another that only the turn reaches.
    (said("What is planned?", focus="Cargo Sled"), {"focus"}),
    (said("What are the Cargo Sled constraints?", focus="the cargo sled in winter"), {"turn_and_focus"}),
    (said("Tell me about Marit Solheim", focus="the Depot Ledger"), {"turn", "focus"}),
    # An earlier message, or a page that was read, settles what one word of the turn only points at.
    (said("depot stock", "u Open the Depot Ledger."), {"turn"}),
    (said("depot stock", refs=["Knowledge Base/Systems/Depot Ledger.md"]), {"turn"}),
    # The turn only points back: the newest message of the user that names something says at what.
    (said("When is it due?", "u Tell me about the Cargo Sled.", "a Here it is.", "u thanks"), {"conversation"}),
    (said("Review it", "u Compare the Cargo Sled with the Depot Ledger."), {"conversation"}),
    (said("Review it", "u Show the Cargo Sled.", "u And now the Depot Ledger?"), {"conversation"}),
    # The assistant's words name no subject, and a turn that says more than the subject's name is not carried.
    (said("When is it due?", "a I looked at the Cargo Sled."), set()),
    (said("Draft the email about it", "u Tell me about the Cargo Sled."), set()),
    # A conversation past its bounds is cut, and one that says nothing is none.
    (said("What is planned?", focus="Cargo Sled " + "and the winter schedule " * 12), {"focus"}),
    (said("When is it due?", *(f"u Tell me about the Cargo Sled, part {part}." for part in range(8))), {"conversation"}),
    (said("What are the Cargo Sled constraints?", focus=" "), {"turn"}),
    # An agent's new subject takes the turn's place, whatever the turn itself reaches.
    (refreshed("Tell me about Marit Solheim", focus="the Depot Ledger"), {"focus"}),
    (refreshed("What is planned?", focus="Cargo Sled winter rules"), {"focus"}),
    # A page that was read does not settle what an agent's own words mean.
    (refreshed("marit", focus="the depot", refs=["Knowledge Base/Systems/Depot Ledger.md"]), set()),
    (refreshed("Go on", "u Tell me about the Cargo Sled.", focus="When is it due?"), {"conversation"}),
    (refreshed("What is planned?", focus="unheard of subject"), set()),
    (refreshed("Tell me about Marit Solheim"), set()),
)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_conversation_leads_where_python_says(vault_root, engine, tmp_path, packets):  # noqa: F811
    """Catches an earlier message that makes a lead by itself, one that is not heard, and a subject from the
    assistant. Catches an agent's new subject that the turn's own words still pull along."""
    served = same_parts(vault_root, engine, tmp_path, packets, LOOSE, [args for args, _ in CASES])
    origins = [{item.get("origin", "turn") for item in packet["turn_slice"]["items"]} for packet in served]
    assert origins == [expected for _, expected in CASES], origins
    assert {packet["generation"]["conversation"] for packet in served} == {"absent", "applied", "truncated"}
    intents = {packet["intent_resolution"]["status"] for packet in served if "intent_resolution" in packet}
    assert {"resolved", "unresolved"} <= intents, intents

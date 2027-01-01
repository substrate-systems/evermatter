"""Whole recall replies for the task’s pages and nearby recordings."""

import json
import os
import random
import uuid

import pytest

from test_read_page_parity import coordinator_url  # noqa: F401
from test_recall_work_parity import (
    NOTES,
    RESEARCH,
    STORES,
    TALKS,
    built_engine,  # noqa: F401
    engine,  # noqa: F401
    install_knowing,
    packets,  # noqa: F401
    page,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    talk,
    vault_root,  # noqa: F401
)

from evermatter import context_fit, procedure_approval, recall_recording, source_corrections

SEED = int(os.environ.get("NEAR_SEED", "8271"))
# A service write gives the test store its deferred index before the batch of invented pages arrives.
STEPS = [("create_note", {"title": "Kiln chart", "type": "insight", "unlinked_reason": "standalone",
                          "content": "## Observations\n- [finding] The glaze sets overnight. #kiln"})]


def silence(root, identity):
    receipt = source_corrections.receipt_root(root) / f"{identity}.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text("{}", encoding="utf-8")


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_successors(vault_root, engine, tmp_path, packets):  # noqa: F811
    rng = random.Random(SEED)
    pages, expected, turns = {}, {}, []
    hidden = []
    for number in range(6):
        label = f"Spindle {rng.randrange(100000)}"
        lead = f"{NOTES}/spindle-{number}.md"
        target = f"{RESEARCH}/sample-{number}.md"
        identity = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        fields = {"evermatter_id": identity} if number % 3 else {}
        pages[target] = page(f"Assay {number}", "The kiln is cold.", type="source", source_type="research", **fields)
        if number % 3 == 2:
            pages[target] = pages[target].replace("status: active", "status: superseded")
            hidden.append(identity)
            expected[lead] = None
        else:
            expected[lead] = f"evermatter://memory/{identity}" if fields else target
        pages[lead] = page(label, "Retired gauge.", status="superseded", superseded_by=f'"[[{target}]]"')
        turns.append({"turn": f"Which gauge replaced {label}?", "max_chars": rng.randrange(4000, 8001)})
    # A corrected Source can still match the turn, but neither its words nor its identity may leave.
    silent = f"{RESEARCH}/lost-spindle.md"
    identity = str(uuid.UUID(int=rng.getrandbits(128), version=4))
    pages[silent] = page("Spindle gauge", "Marbled oxides.", type="source", source_type="research", evermatter_id=identity)
    hidden.extend((silent, identity, "Marbled oxides"))
    silence(vault_root, identity)
    for _ in range(int(os.environ.get("NEAR_EXTRA", "0"))):
        turns.append({"turn": f"Which spindle gauge fits kiln {rng.getrandbits(32)}?", "max_chars": rng.randrange(1200, 8001)})
    turns.append("Kiln chart")
    served = same_parts(vault_root, engine, tmp_path, packets, pages, turns, files=True, steps=STEPS)
    found = {item["source_ref"]: item.get("successor_ref") for packet in served
             for item in packet["task_context"]["candidates"] if item.get("current") is False}
    assert found == expected
    assert not any(value in json.dumps(served) for value in hidden)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_recordings(vault_root, engine, tmp_path, packets, monkeypatch):  # noqa: F811
    rng = random.Random(SEED)
    identity = str(uuid.UUID(int=rng.getrandbits(128), version=4))
    silence(vault_root, identity)
    line = "Dappled plumes crossed the western ridge before evening."
    hidden = f"Knowledge Base/{TALKS}/private.wav.md"
    direct = "Copper swifts nested in the narrow crevice above the old quarry."
    other = "Silver moths waited beside the glowing embers until midnight."
    pages = STORES | {
        f"Knowledge Base/{TALKS}/swifts.wav.md": talk("swifts.wav", direct).replace("[0:05] [Speaker A]: ", ""),
        f"Knowledge Base/{TALKS}/moths.wav.md": talk("moths.wav", other).replace("[0:05] [Speaker A]: ", ""),
        f"{NOTES}/cliff.md": page("Cliff survey", "Wind speed.\n\n## Log\n\nSwifts nested.",
                                   sources=f'["[[{TALKS}/swifts.wav]]"]'),
        f"{NOTES}/hearth.md": page("Hearth survey", "Ash depth.", sources=f'["[[{TALKS}/moths.wav]]"]'),
        f"Knowledge Base/{TALKS}/flight.wav.md": talk("flight.wav", line),
        hidden: talk("private.wav", line + " Cobalt wing.").replace("---\n", f"---\nevermatter_id: {identity}\n", 1),
    }

    def calls():
        yield direct
        yield other
        yield other + " Rope sail"
        yield "Kiln chart"
        monkeypatch.setenv("EVERMATTER_DISABLE_GRAPH_INDEX", "1")
        yield line

    # Both discoveries end as left_out, so observe which one Python took before it looked for a timestamp.
    choose, outcomes = recall_recording.choose, {}

    def watched(root, choice, **kwargs):
        result = choose(root, choice, **kwargs)
        if choice.recording:
            outcomes[choice.recording] = choice.outcome
        return result

    monkeypatch.setattr(recall_recording, "choose", watched)
    install_knowing(tmp_path, monkeypatch, pages, [direct, other, line, "Kiln chart"])
    served = same_parts(vault_root, engine, tmp_path, packets, pages, calls(), steps=STEPS, meaning=True)
    assert outcomes[f"Knowledge Base/{TALKS}/swifts.wav.md"] == "attached"
    assert outcomes[f"Knowledge Base/{TALKS}/moths.wav.md"] == "brought_in"
    for packet, name in zip(served[:2], ("cliff", "hearth"), strict=True):
        block = packet["task_context"]
        assert block["cited_recording"] == {"outcome": "left_out"}
        assert f"{NOTES}/{name}.md" in {item["source_ref"] for item in block["candidates"]}
    displaced = served[2]["task_context"]
    assert displaced["cited_recording"]["displaced"]
    assert {"role": "task_context", "reason": "lane_truncated"} in displaced["missing"]
    block = served[-1]["task_context"]
    assert block["cited_recording"] == {"outcome": "read_failed"}
    assert block["missing"].count({"role": "task_context", "reason": "lane_failed"}) == 1
    assert not any(value in json.dumps(served) for value in (hidden, identity, "Cobalt wing"))


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_no_method_to_judge(vault_root, engine, tmp_path, packets, monkeypatch):  # noqa: F811
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "invented-glaze")
    rng = random.Random(SEED)
    pages = {}
    for number in range(3):
        identity = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        (procedure_approval.ledger_root(vault_root) / identity).mkdir(parents=True)
        path = f"{NOTES}/sample-{number}.md"
        if number == 2:
            silence(vault_root, identity)
        pages[path] = page(f"Trial {number}", "Salted water.\n\n## Log\n\nClay sample.", evermatter_id=identity,
                           status="superseded" if number == 1 else "active")

    def calls():
        yield {"turn": "Kiln chart and clay sample"}
        # A session fetch runs no selection, even on a host configured for it.
        monkeypatch.setenv(context_fit.METHOD_FIT_ENV, str(tmp_path / "placement.json"))
        yield {"turn": "", "client": "claude-code", "session": "ep-" + "7a" * 16}

    turn, empty = same_parts(vault_root, engine, tmp_path, packets, pages, calls(), steps=STEPS, hook=True)
    found = {item["source_ref"] for item in turn["task_context"]["candidates"]}
    assert set(pages) - {path} <= found
    assert empty["task_context"]["state"] == "empty"
    assert not any(value in json.dumps([turn, empty]) for value in (path, identity, "Trial 2"))

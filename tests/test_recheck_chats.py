"""Independent probes of a chat that is longer than the import reads. Every chat here is invented."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from test_app_export_import import (  # noqa: F401 - the fixtures, by name
    _private_journal_folder,
    chatgpt_conversation,
    claude_conversation,
    file_to_done,
    source_pages,
    stage_export,
    title_of,
    vault,
)

from evermatter import adoption_plan, export_transcripts

LIMIT = adoption_plan.INLINE_TEXT_MAX_BYTES
CUT = export_transcripts.CHAT_CUT_SHORT
LINES = {
    "pottery": "釉薬の配合と窯の温度について、もう一度まとめます。\n",
    "orchard": "التفاح يحتاج إلى تقليم في آخر الشتاء 🍏\n",
    "rowing": "the oarlock sits four fingers above the gunwale and the blade is feathered low\n",
}


@pytest.mark.parametrize("subject", sorted(LINES))
def test_probe_the_cut_keeps_the_start_whole_and_fits(subject):
    line = LINES[subject]
    shown = [("You", None, f"{subject} {number}\n\n{line * 4000}") for number in range(40)]
    whole = f"# {subject}\n\n" + "\n\n".join(f"**You**\n\n{body}" for _label, _moment, body in shown) + "\n"
    made = export_transcripts._transcript(subject, shown)
    assert len(whole.encode()) > LIMIT >= len(made.encode()) > LIMIT - 4096
    start, _, rest = made.partition(CUT)
    assert rest.strip() == "[40 messages in all]" and whole.startswith(start.rstrip()) and "\ufffd" not in made
    few = shown[:2]
    short = f"# {subject}\n\n" + "\n\n".join(f"**You**\n\n{body}" for _label, _moment, body in few) + "\n"
    assert export_transcripts._transcript(subject, few) == short


@pytest.mark.parametrize("build", [chatgpt_conversation, claude_conversation], ids=["chatgpt", "claude"])
@pytest.mark.parametrize("subject", sorted(LINES))
def test_probe_a_long_chat_that_went_on_after_the_first_import(vault: Path, build, subject):  # noqa: F811
    """A newer export holds the same long chat with one more message at its end: what does the person hear of it?"""
    line = LINES[subject]
    long = build(0)
    body = line * (LIMIT // len(line.encode()) + 500)
    if build is claude_conversation:
        long["chat_messages"][1]["text"] = body
    else:
        long["mapping"][long["current_node"]]["message"]["content"]["parts"] = [body]
    first = file_to_done(vault, stage_export(vault, [long, build(1)]))
    before = source_pages(vault)

    grown = copy.deepcopy(long)
    if build is claude_conversation:
        grown["chat_messages"].append({**grown["chat_messages"][0], "text": "one more question about the lighthouse"})
    else:
        last = grown["current_node"]
        node = copy.deepcopy(grown["mapping"][last])
        node.update(id="later", parent=last, children=[])
        node["message"]["content"]["parts"] = ["one more question about the lighthouse"]
        grown["mapping"][last]["children"] = ["later"]
        grown["mapping"]["later"] = node
        grown["current_node"] = "later"
    view = file_to_done(vault, stage_export(vault, [grown, build(1)]))
    after = source_pages(vault)
    new = [path for path in after if path not in before]
    kept = [path.name for path in (vault / "Knowledge Base" / "Sources").rglob("*") if path.is_file()
            and b"one more question about the lighthouse" in path.read_bytes()]
    told = [path for path in new if "session" == after[path][0]["source_type"]]
    pytest.fail("MEASURED " + json.dumps({
        "first": first["progress"], "second": view["progress"], "left_out": view.get("left_out"), "new pages": new,
        "new chat pages": told, "files with the new message": kept,
        "title kept": any(front.get("title") == title_of(0) for front, _text in after.values())}), pytrace=False)

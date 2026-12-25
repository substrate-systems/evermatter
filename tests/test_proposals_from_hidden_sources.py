"""An import proposal holds a draft that was written from its sources, so it is hidden with any of them.

The owner's agent proposes notes from two Sources of one import. One Source is hidden from the guest by a rule, or closed
to everyone by `_access.yaml` after the proposal was made. The queue, the counts and the item then answer as if that
proposal had never been made.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_derived_identifier_egress import KB, NOTES, _call, _materialize, _page, _reset, _writer
from test_derived_identifier_egress import granted_writer as granted_writer

GUEST = _writer("external")
SHUT, OPEN = f"{KB}/Sources/Shut/marmot plan.md", f"{KB}/Sources/Open/plain.md"
HIDDEN_WORDS = ("Marmot", "marmot", "Marmalade", "Shut")
pytestmark = [pytest.mark.usefixtures("granted_writer"), pytest.mark.timeout(300)]


def _source(title: str, text: str) -> str:
    return f"---\ntype: source\ntitle: {title}\nsource_type: article\n---\n\n# {title}\n\n{text}\n"


def _compiled(path: str, title: str, words: str, fingerprint: str) -> dict:
    return {"kind": "compilation", "why": f"{words} belong together", "bindings": {"run_fingerprint": fingerprint},
            "payload": {"sources": [path], "title": title, "note_type": "insight",
                        "content": f"# {title}\n\n## Observations\n\n- [adoption finding] {words} are kept here. #adoption\n"}}


def _full(vault: Path, who: object, command: str, **arguments: object) -> dict:
    """The whole reply, with its diagnostics beside the rest."""
    reply = _call(vault, who, command, response_detail="full", **arguments)
    return {**reply, **(reply.get("diagnostics") or {})}


def _proposed(root: Path, way: str, *, hidden: bool) -> tuple[Path, str, list[dict]]:
    """A vault whose owner has proposed a note from the open Source, and with `hidden` one from the hidden Source and an entity."""
    pages = {f"{NOTES}/open.md": _page("Open", "An open page."), OPEN: _source("Plain", "Plain facts."),
             SHUT: _source("Marmot plan", "Marmalade facts.")}
    vault = _materialize(root / "vault", pages, "external", "Sources/Shut/**" if way == "rule" else "Notes/Nowhere/**")
    (vault / "Old Notes").mkdir()
    (vault / "Old Notes" / "a.md").write_text("# A\n\nFirst note about widgets.\n", encoding="utf-8")
    run_id = _call(vault, None, "adoption_studio", action="start", path="Old Notes")["run_id"]
    full = _full(vault, None, "adoption_studio", action="status", run_id=run_id, view="full")
    mark = full["inventory_fingerprint"]
    offers = [_compiled(OPEN, "Plain dossier", "Plain words", mark)]
    if hidden:
        offers.append(_compiled(SHUT, "Marmot dossier", "Marmalade secrets", mark))
    made = _full(vault, None, "adoption_studio", action="propose", run_id=run_id, proposals=offers)
    assert "proposals" in made, made
    assert [row["status"] for row in made["proposals"]] == ["proposed"] * len(offers), made
    if way == "excluded":
        (vault / KB / "_access.yaml").write_text("excluded:\n  - Sources/Shut\n", encoding="utf-8")
    _reset()
    return vault, run_id, made["proposals"]


def _counts(vault: Path, who: object, run_id: str) -> list[object]:
    queue = _full(vault, who, "review_memory", mode="adoption", limit=20)
    status = _full(vault, who, "adoption_studio", action="status", run_id=run_id)
    told = json.dumps([queue, status])
    assert not [word for word in HIDDEN_WORDS if word in told]
    return [queue["total"], queue["shown"], queue["filtered"], [item["title"] for item in queue["items"]], status["proposals_summary"]]


@pytest.mark.parametrize("way, who", [("rule", GUEST), ("excluded", GUEST), ("excluded", None)])
def test_a_proposal_from_a_hidden_source_answers_as_one_that_was_never_made(way, who, tmp_path: Path) -> None:
    with_it, run_id, (_open, shut) = _proposed(tmp_path / "with", way, hidden=True)
    without, other_id, (kept,) = _proposed(tmp_path / "without", way, hidden=False)
    counts = _counts(with_it, who, run_id)
    assert counts == _counts(without, who, other_id)
    assert counts[3] == ["Plain dossier"] and counts[4]["proposed"] == 1
    assert "Plain words" in json.dumps(_call(without, who, "review_item_context", ref=kept["ref"]))

    unknown = shut["ref"][:-4] + ("0000" if not shut["ref"].endswith("0000") else "1111")
    asks = {
        "review_item_context": {},
        "triage_memory": {"action": "dismiss", "why": "no use"},
        "adoption_studio": {"action": "apply-proposal", "why": "approve it", "expected_fingerprint": shut["fingerprint"]},
    }
    for command, arguments in asks.items():
        told, never = (json.dumps(_call(with_it, who, command, ref=ref, **arguments)) for ref in (shut["ref"], unknown))
        assert told.replace(shut["ref"], "<ref>") == never.replace(unknown, "<ref>"), command
        assert "__error__" in told, command


def test_the_owner_still_reads_a_proposal_that_a_rule_hides_from_a_guest(tmp_path: Path) -> None:
    vault, _run_id, (_open, shut) = _proposed(tmp_path, "rule", hidden=True)
    queue = _full(vault, None, "review_memory", mode="adoption", limit=20)
    assert [item["title"] for item in queue["items"]] == ["Plain dossier", "Marmot dossier"]
    assert "Marmalade secrets" in json.dumps(_call(vault, None, "review_item_context", ref=shut["ref"]))

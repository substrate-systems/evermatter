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

from evermatter import adoption_proposals
from evermatter.governance.principal import library_scope, request_scope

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


@pytest.mark.parametrize("way, who", [("rule", GUEST), ("excluded", GUEST), ("excluded", None)])
def test_a_proposal_that_names_a_hidden_page_is_checked_as_one_that_names_no_page(way, who, tmp_path: Path) -> None:
    pages = {OPEN: _source("Plain", "Plain facts."), SHUT: _source("Marmot plan", "Marmalade facts."),
             f"{NOTES}/open.md": _page("Open", "An open page."), f"{NOTES}/Shut/taken.md": _page("Taken", "Marmalade words.")}
    vault = _materialize(tmp_path / "vault", pages, "external", "**/Shut/**" if way == "rule" else "Notes/Nowhere/**")
    (vault / "Old Notes").mkdir()
    (vault / "Old Notes" / "a.md").write_text("# A\n\nFirst note about widgets.\n", encoding="utf-8")
    if way == "excluded":
        (vault / KB / "_access.yaml").write_text("excluded:\n  - Sources/Shut\n  - Notes/Shut\n", encoding="utf-8")
        _reset()
    run_id = _call(vault, None, "adoption_studio", action="start", path="Old Notes")["run_id"]
    mark = _full(vault, None, "adoption_studio", action="status", run_id=run_id, view="full")["inventory_fingerprint"]
    page, source = f"{NOTES}/Shut/taken.md", SHUT

    def answers(name: str) -> str:
        def at(path: str) -> str:
            return f"{path.rsplit('/', 1)[0]}/{name}.md" if name else path

        payloads = [
            ("relation", {"from": f"{NOTES}/open.md", "to": at(page), "relation": "relates_to"}),
            ("reconciliation", {"subject_path": f"{NOTES}/open.md", "duplicate_of": at(page), "resolution": "keep-both"}),
            ("reconciliation", {"subject_path": at(page), "duplicate_of": f"{NOTES}/open.md", "resolution": "keep-both"}),
            ("supersession", {"old_path": at(page), "title": "New", "content": "# New\n\nWords.\n"}),
            ("compilation", {"sources": [at(source)], "title": "New", "note_type": "insight", "content": "# New\n\nWords.\n"}),
            ("compilation", {"sources": [at(page)], "title": "New", "note_type": "insight", "content": "# New\n\nWords.\n"}),
        ]
        told = []
        for kind, payload in payloads:
            read = {path: "0" * 64 for path in (payload.get("old_path"), *payload.get("sources", ())) if path}
            bindings = {"run_fingerprint": mark, **({"sources": read} if read else {})}
            offer = {"kind": kind, "why": "they belong together", "bindings": bindings, "payload": payload}
            reply = _full(vault, who, "adoption_studio", action="propose", run_id=run_id, proposals=[offer])
            row = reply["proposals"][0]
            assert row["status"] != "proposed", (kind, row)
            told.append({"status": row["status"], "findings": row["findings"]})
            # The fingerprint covers the names that the caller sent, and nothing that the vault holds of a hidden page.
            with library_scope() if who is None else request_scope(who):
                assert not adoption_proposals._live_bindings(vault, {}, kind, payload)["sources"]
        return json.dumps(told).replace(name or "taken", "<name>")

    # The hidden Source has another file name than the hidden page, and no answer may give either.
    assert answers("").replace("marmot plan", "<name>") == answers("no such page")
    # A link in an open folder is no way around it.
    door = vault / NOTES / "door.md"
    try:
        door.symlink_to(vault / page)
    except OSError:
        return  # Windows refuses a link without a privilege.
    with library_scope() if who is None else request_scope(who):
        assert not adoption_proposals._live_bindings(vault, {}, "supersession", {"old_path": f"{NOTES}/door.md"})["sources"]


def test_a_guest_who_repeats_a_proposal_of_the_owner_gets_one_of_their_own(tmp_path: Path) -> None:
    vault, run_id, _made = _proposed(tmp_path, "rule", hidden=False)
    mark = _full(vault, None, "adoption_studio", action="status", run_id=run_id, view="full")["inventory_fingerprint"]
    offer = {"kind": "entity", "why": "it comes up often", "bindings": {"run_fingerprint": mark},
             "payload": {"name": "Widget", "entity_type": "concept", "summary": "A small part."}}
    first, second, again = (
        _full(vault, who, "adoption_studio", action="propose", run_id=run_id, proposals=[offer])["proposals"][0]
        for who in (None, GUEST, GUEST)
    )
    assert first["status"] == second["status"] == "proposed", (first, second)
    assert again["ref"] == second["ref"] != first["ref"]
    assert "A small part" in json.dumps(_call(vault, GUEST, "review_item_context", ref=second["ref"]))
    assert "__error__" in _call(vault, GUEST, "review_item_context", ref=first["ref"])

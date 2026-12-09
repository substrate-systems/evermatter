"""A restricted writer cannot tell a class-withheld Source from an absent one.

OpenSpec propagate-sensitivity-through-derivation, task 5.2 (the unresolved-link case). A Source that a
sensitivity class withholds from a fenced writer is cited in the two ways a writer can cite it: through
`remember`'s `sources`, and through a page whose frontmatter `sources` names it. Each answer must equal the
answer for a Source that does not exist, and the citing note must inherit no class, because a note that
vanished from the writer's own reads would tell it that the Source exists.
"""

from __future__ import annotations

import json

import pytest
from granted_writer import grant_writer
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_surface import answer
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_rederive import settle_to_the_end
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, schema
from evermatter.governance import egress, membership
from evermatter.governance.principal import library_scope, request_scope
from evermatter.vault_store import derivation, page_lifetimes, page_sensitivity, read, write

CLASS_SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
WITHHELD = "Knowledge Base/Sources/Clinic Panel.md"
ABSENT_TITLE = "Harbor Panel"
ANCHOR = "Knowledge Base/Notes/Insights/anchor.md"
INBOX = "Knowledge Base/Notes/Inbox/writer"
_COMMANDS = {command.name: command for command in commands.PRODUCT_COMMANDS}


@pytest.fixture
def fenced_writer(served, writer, tmp_path, monkeypatch):  # noqa: F811
    """A writer fenced from the health class, which writes only its inbox, in a vault that holds one health Source."""
    scopes = served / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "health.yaml").write_text(
        f"governance_version: 1\nid: {CLASS_SCOPE}\nsensitivity: [health]\ndefault_deny: true\n")
    write.commit(writer, put(WITHHELD, b"---\ntype: source\nsensitivity: [health]\n---\n# Clinic Panel\n\nCaptured text.\n"))
    write.commit(writer, put(ANCHOR, b"---\ntype: insight\nstatus: active\n---\n# Anchor\n\nShared anchor text.\n"))
    with library_scope():
        derivation.drain(served, writer)
    return grant_writer(served, tmp_path, monkeypatch, writable_paths=["Notes/Inbox/writer/**"],
                        capture_paths=[INBOX], protected=[CLASS_SCOPE], vocabulary=True)("external")


def _as(root, who, command, **arguments):
    egress.clear_decision_memo()
    membership.clear_memo()
    with request_scope(who):
        return answer(_COMMANDS[command], root, arguments, schema.load_source_schema(root), store=True)


def _without(value, *texts):
    """The answer with each text that names the write itself (its path or title) replaced by one placeholder."""
    rendered = json.dumps(value, sort_keys=True)
    for text in texts:
        rendered = rendered.replace(text, "<this write>")
    return json.loads(rendered)


def test_remember_answers_a_class_withheld_source_as_a_missing_one(fenced_writer, served):  # noqa: F811
    content = ("## Finding\n\nA durable conclusion.\n\n## Observations\n\n- [finding] One bath runs every stage.\n\n"
               f"## Relations\n\n- supports [[{ANCHOR.removesuffix('.md')}]]\n")

    withheld = _as(served, fenced_writer, "remember", content=content, title="Cites one original",
                   note_type="insight", sources=["Clinic Panel"])
    missing = _as(served, fenced_writer, "remember", content=content, title="Cites another original",
                  note_type="insight", sources=[ABSENT_TITLE])

    assert _without(withheld, "Cites one original", "cites-one-original") == _without(
        missing, "Cites another original", "cites-another-original")
    # The compiled source closure refuses a citation it cannot resolve, so both answers are that refusal.
    assert "UNRESOLVED_SOURCE_CITATION" in json.dumps(missing), missing


def test_a_page_citing_a_class_withheld_source_inherits_nothing_and_answers_as_one_citing_a_missing_source(
        fenced_writer, served, writer):  # noqa: F811
    paths = {"withheld": f"{INBOX}/one.md", "missing": f"{INBOX}/two.md"}
    cited = {"withheld": "Clinic Panel", "missing": ABSENT_TITLE}

    def body(label):
        return f"---\ntype: note\nsources: ['[[{cited[label]}]]']\n---\n# Field note\n\nA plain field note.\n"

    # The first save of a session carries a one-time capture prompt, so a control save takes it first.
    _as(served, fenced_writer, "manage_memory_file", operation="create", path=f"{INBOX}/control.md",
        content="# Control\n\nA plain control note.\n")
    created = {label: _as(served, fenced_writer, "manage_memory_file", operation="create", path=path,
                          content=body(label)) for label, path in paths.items()}
    with library_scope():
        settle_to_the_end(served, writer)
    reads = {label: _as(served, fenced_writer, "read_memory", path=path) for label, path in paths.items()}

    for created_answer in created.values():
        created_answer.pop("after_hash", None)  # The two pages' bytes differ by the cited title, so their hashes differ.
    assert _without(created["withheld"], paths["withheld"], cited["withheld"]) == _without(
        created["missing"], paths["missing"], cited["missing"])
    assert created["withheld"].get("path") == paths["withheld"], created["withheld"]
    assert "__error__" not in created["withheld"] and "refusal" not in created["withheld"], created["withheld"]
    assert "A plain field note." in json.dumps(reads["withheld"]), reads["withheld"]
    for read_answer in reads.values():
        for own in ("id", "mtime", "content_hash"):  # Each page's own identity, time and bytes.
            read_answer.pop(own, None)
    assert _without(reads["withheld"], paths["withheld"], cited["withheld"]) == _without(
        reads["missing"], paths["missing"], cited["missing"])
    with read.request_snapshot(served), read.snapshot(served) as view:
        stamps = page_lifetimes.by_path(view.connection, list(paths.values()))
        proofs = page_sensitivity.current(view.connection, [(path, stamps[path].identity) for path in paths.values()])
    assert {path: proof.classes.effective for (path, _identity), proof in proofs.items()} == {
        path: frozenset() for path in paths.values()}



def test_a_recap_about_a_class_withheld_page_answers_as_one_about_a_missing_page(
        served, writer, tmp_path, monkeypatch):  # noqa: F811
    scopes = served / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "health.yaml").write_text(
        f"governance_version: 1\nid: {CLASS_SCOPE}\nsensitivity: [health]\ndefault_deny: true\n")
    write.commit(writer, put("Knowledge Base/Sources/Clinic Notes.md",
                             b"---\ntype: source\nexomem_id: 7d1e2c3b-4a59-4687-9a0b-1c2d3e4f5a6b\nsensitivity: [health]\n"
                             b"---\n# Clinic Notes\n\nCaptured text.\n"))
    with library_scope():
        derivation.drain(served, writer)
    recorder = grant_writer(served, tmp_path, monkeypatch, writable_paths=["Sources/Episodes/**"],
                            capture_paths=["Knowledge Base/Sources/Episodes"], protected=[CLASS_SCOPE],
                            vocabulary=True)("external")
    refs = {"withheld": "exomem://memory/7d1e2c3b-4a59-4687-9a0b-1c2d3e4f5a6b",
            "missing": "exomem://memory/2f3e4d5c-6b7a-4988-8c9d-0e1f2a3b4c5d"}
    saved = {label: _as(served, recorder, "episode_memory", action="record", subject=f"{label} call",
                        summary="A short call.", worked_on=["Went over the plan"], about=[ref])
             for label, ref in refs.items()}
    with library_scope():
        settle_to_the_end(served, writer)

    # The recorder drops a ref its writer cannot read exactly as it drops one that names no page.
    assert {label: answer_.get("about_skipped") for label, answer_ in saved.items()} == {"withheld": 1, "missing": 1}
    assert sorted(saved["withheld"]) == sorted(saved["missing"])
    for answer_ in saved.values():
        page = json.dumps(_as(served, recorder, "read_memory", path=answer_["path"]))
        assert "7d1e2c3b" not in page and "2f3e4d5c" not in page, page

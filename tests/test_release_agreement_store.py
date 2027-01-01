"""A stored file follows the page that the vault serves, also while that page has no file on the disk."""

from __future__ import annotations

import unicodedata

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_collection_store_batched_page_access import batch_answers, scalar_answers
from test_derived_identifier_egress import _materialize

from evermatter import commands
from evermatter.governance import egress, membership, page_admission, principal
from evermatter.vault_store import read

GUEST = "external"
FOLDER = "Evidence/work/exports"


@pytest.mark.parametrize("name, beside, pointer", [
    ("plan.pdf", "plan.pdf.md", True), ("plan.pdf", "plan.pdf.md", False), ("plan.md", "plan-notes.md", False),
], ids=["bound", "older", "markdown"])
def test_a_file_follows_its_page_before_the_page_has_a_file(tmp_path, vault_backend, name, beside, pointer):
    stored, page = (f"Knowledge Base/{FOLDER}/{leaf}" for leaf in (name, beside))
    field = f"evidence_file: {stored}\n" if pointer else ""
    vault = _materialize(tmp_path / "vault", {
        stored: "---\ntype: insight\n---\nPlan.\n",
        page: f"---\ntype: source\n{field}---\nThe plan.\n",
    }, GUEST, f"{FOLDER}/{beside}")
    who = principal.RequestPrincipal(audience_id=GUEST, surface="mcp", resolved=True)

    def released(path: str) -> bool:
        with principal.request_scope(who), read.request_snapshot(vault, holder="test"):
            return egress.release_allows_download(vault, path, principal=who)

    assert not released(page)
    assert not released(stored)
    (vault / page).unlink()
    assert released(stored) == (vault_backend == "file")  # A vault of files has no page any more.
    if vault_backend == "store" and stored.endswith(".md"):
        (vault / stored).unlink()
        (vault / stored).mkdir()  # What the disk has in its place does not turn the served file into a folder.
        assert not released(stored)


@pytest.mark.parametrize("folder", ["Evidence/work/exports", "Sources/Other"])
@pytest.mark.parametrize("pointer", [True, False], ids=["bound", "older"])
def test_a_captured_markdown_file_is_read_and_found_only_with_its_page(tmp_path, vault_backend, folder, pointer):
    stored, page = (f"Knowledge Base/{folder}/{leaf}" for leaf in ("clay.md", "clay-notes.md"))
    note, other = "Knowledge Base/Notes/clay.md", "Knowledge Base/Notes/clay-notes.md"
    field = f"evidence_file: {stored}\n" if pointer else ""
    vault = _materialize(tmp_path / "vault", {
        stored: "---\ntype: source\ntitle: Clay\n---\n# Clay\n\n- [fact] The glazing trial. ^kiln-a\n",
        page: f"---\ntype: source\n{field}---\nAbout the file.\n",
        note: f"---\ntype: insight\ntitle: Kiln\n---\n# Kiln\n\nThe glazing plan.\n\n![[{folder}/clay#^kiln-a]]\n",
        other: "---\ntitle: Withheld\n---\nA note of its own.\n",
    }, GUEST, "**/clay-notes.md")
    guest = principal.RequestPrincipal(audience_id=GUEST, surface="mcp", resolved=True)
    owner = principal.owner_principal()

    def text(path: str, who) -> str:
        with principal.request_scope(who), read.request_snapshot(vault, holder="test"):
            try:
                return str(commands.op_get(vault, path, include_raw=True))
            except ValueError as error:
                assert str(error) == f"NOT_FOUND: file does not exist: {path}"
                return ""

    def found(who) -> str:
        with principal.request_scope(who), read.request_snapshot(vault, holder="test"):
            return str(commands.op_find(vault, query="glazing", mode="keyword"))

    def shown(who) -> str:
        with principal.request_scope(who), read.request_snapshot(vault, holder="test"):
            return str(commands.read_memory_stored(vault, note, expand_embeds=True)["embeds"])

    def listed(who) -> set[str]:
        with principal.request_scope(who), read.request_snapshot(vault, holder="test"), read.snapshot(vault) as view:
            return {path for (path,) in view.governed().execute("SELECT path FROM released_pages")}

    def simple() -> set[str]:
        with principal.request_scope(owner), read.request_snapshot(vault, holder="test"):
            return set(page_admission.proven_simple(vault, [stored, page, note]))

    assert "glazing trial" in text(stored, owner) and stored in found(owner)
    if vault_backend == "store":  # Only the store expands an embedded unit.
        assert "glazing trial" in shown(owner) and "glazing trial" not in shown(guest)
        assert {stored, page, note} <= listed(owner)
        assert note in listed(guest) and not {stored, page} & listed(guest)
        for who, allowed in ((owner, True), (guest, False)):
            answers = {stored: allowed, page: allowed, note: True}
            assert batch_answers(vault, who, list(answers)) == scalar_answers(vault, who, list(answers)) == answers
    assert simple() == ({page, note} if vault_backend == "store" else set())
    with principal.request_scope(guest), read.request_snapshot(vault, holder="test"):
        assert egress.full_release_among(vault, [stored, note]) == {note}
    assert text(page, guest) == text(stored, guest) == ""
    assert stored not in found(guest) and "glazing trial" not in found(guest)
    assert "glazing plan" in text(note, guest) and note in found(guest)
    with principal.request_scope(guest), read.request_snapshot(vault, holder="test"):
        assert egress.release_allows_download(vault, note, principal=guest)


def test_the_read_door_lets_a_captured_file_leave_only_with_its_page(tmp_path):
    """The door asks of each page that the engine recorded, and of each page that a link in the reply can also mean."""
    from evermatter import read_door, read_door_search, read_door_serve, read_engine_client

    stored, page = (f"Knowledge Base/Sources/Other/{leaf}" for leaf in ("clay.md", "clay-notes.md"))
    note = "Knowledge Base/Notes/clay.md"
    vault = _materialize(tmp_path / "vault", {
        stored: "---\ntype: source\ntitle: Clay\n---\nThe glazing trial.\n",
        page: f"---\ntype: source\nevidence_file: {stored}\n---\nAbout the file.\n",
        note: "---\ntype: insight\ntitle: Kiln\n---\nThe glazing plan.\n",
    }, GUEST, "**/clay-notes.md")
    answer = read_engine_client.EngineReply("served", None, {}, records=[{"path": stored}, {"path": note}], revision=1)
    guest = principal.RequestPrincipal(audience_id=GUEST, surface="mcp", resolved=True)
    for who, kept_back in ((principal.owner_principal(), []), (guest, [stored])):
        with principal.request_scope(who), read.request_snapshot(vault, holder="test"):
            assert read_door_search.withheld(vault, answer, {}) == kept_back
            assert read_door_serve._withheld(read_door.Attempt(), vault, [stored, note], whole=False) == kept_back  # noqa: SLF001


@pytest.mark.parametrize("withheld", [True, False])
@pytest.mark.parametrize("stored, typed", [
    ("plan.md", "\uff50lan.md"),
    ("caf\u00e9.md", "cafe\u0301.md"),
    ("cafe\u0301.md", "cafe\u0301.md"),
    ("cafe\u0301.md", "caf\u00e9.md"),
    ("trip\u00a0plan.md", "trip\u00a0plan.md"),
    ("trip\u00a0plan.md", "trip plan.md"),
])
def test_each_spelling_of_a_captured_file_gives_the_same_answer(tmp_path, vault_backend, stored, typed, withheld):
    if vault_backend == "store" and not unicodedata.is_normalized("NFKC", stored):
        pytest.skip("the store holds no page under such a name")
    folder, page = "Knowledge Base/Sources/Other", f"{stored[:-3]}-notes.md"
    vault = _materialize(tmp_path / "vault", {
        f"{folder}/{stored}": "---\ntype: source\ntitle: Clay\n---\nThe glazing trial.\n",
        f"{folder}/{page}": "---\ntype: source\n---\nAbout the file.\n",
    }, GUEST, "**/*-notes.md" if withheld else "**/other.md")
    guest = principal.RequestPrincipal(audience_id=GUEST, surface="mcp", resolved=True)

    def shown(who, name: str) -> bool:
        with principal.request_scope(who), read.request_snapshot(vault, holder="test"):
            try:
                return "glazing trial" in str(commands.op_get(vault, f"{folder}/{name}", include_raw=True))
            except ValueError:
                return False

    assert shown(principal.owner_principal(), stored)
    assert shown(guest, stored) is not withheld
    assert shown(guest, typed) is (shown(principal.owner_principal(), typed) and not withheld)


def test_a_kept_answer_about_a_captured_file_never_passes_from_the_owner_to_a_guest(tmp_path, vault_backend, monkeypatch):
    stored, page, alone = (f"Knowledge Base/{FOLDER}/{leaf}" for leaf in ("clay.md", "clay-notes.md", "slip.md"))
    vault = _materialize(tmp_path / "vault", {
        stored: "---\ntype: source\ntitle: Clay\n---\nThe glazing trial.\n",
        page: "---\ntype: source\n---\nAbout the file.\n",
        alone: "---\ntype: source\ntitle: Slip\n---\nThe slip trial.\n",
    }, GUEST, "**/clay-notes.md")
    guest = principal.RequestPrincipal(audience_id=GUEST, surface="mcp", resolved=True)
    looked = []
    beside = membership.has_page_beside
    monkeypatch.setattr(membership, "has_page_beside", lambda root, path: looked.append(path) or beside(root, path))

    def kept(who) -> tuple[object, dict[str, bool], dict[str, bool]]:
        """The name under which a search keeps its answers, the answers by batch that it keeps, and those path by path."""
        with principal.request_scope(who), read.request_snapshot(vault, holder="test"):
            admission = egress.content_admission(vault, who).admission
            many = admission.decide_many([stored, alone], True)
            one = {path: admission.decide(path, True) for path in (stored, alone)}
            return admission.identity(), *({path: allowed for path, (allowed, keep) in answers.items() if keep}
                                           for answers in (many, one))

    owner_name, *owner_answers = kept(principal.owner_principal())
    assert owner_answers == [{stored: True, alone: True}] * 2
    assert not looked  # The owner gets the file whatever the page says, so nobody asks for the page.
    guest_name, *guest_answers = kept(guest)
    assert guest_answers == [{alone: True}] * 2  # The page decides for the guest, so no answer about the file is kept.
    assert owner_name != guest_name

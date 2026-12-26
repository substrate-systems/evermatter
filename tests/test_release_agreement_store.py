"""A stored file follows the page that the vault serves, also while that page has no file on the disk."""

from __future__ import annotations

import pytest
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_derived_identifier_egress import _materialize

from evermatter.governance import egress, principal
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

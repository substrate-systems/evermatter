"""A policy proposal lists, counts and checks the pages as readers get them: from the store, not from their files.

A save in store mode answers before the page's file is written. The projector is off here, so each test decides
when a file arrives.
"""

import hashlib
import json
import sqlite3

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401

from evermatter import reserved_paths
from evermatter.governance import store as governance_store
from evermatter.governance import tokens
from evermatter.governance.principal import owner_principal
from evermatter.governance.tool import GovernanceError, op_govern_memory
from evermatter.vault_store import read, write

SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
SEEN = "Knowledge Base/Notes/Sealed/Seen.md"
LAGGING = "Knowledge Base/Notes/Sealed/Lagging.md"


def body(title, more=""):
    return f"---\ntitle: {title}\ntype: insight\n---\n# {title}\n\n{more}\n".encode()


def govern(root, **arguments):
    with reserved_paths._owner_authority_scope("govern_memory"):
        return op_govern_memory(root, principal=owner_principal(), **arguments)


def propose(root, ceiling):
    """Propose that an external reader gets the sealed folder at ``ceiling``; also the pages that the proposal binds."""
    documents = {
        "scopes/sealed.yaml": f'governance_version: 1\nid: {SCOPE}\npaths: ["Notes/Sealed/**"]\n',
        "rules/sealed.yaml": "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
                             f'scope_ids: ["{SCOPE}"]\naudience: external\nceiling: {ceiling}\n',
    }
    made = govern(root, operation="propose", intent="Seal the folder", documents=documents)
    with sqlite3.connect(governance_store.sidecar_path(root)) as conn:
        [listed] = conn.execute(
            "SELECT membership_manifest FROM governance_proposals WHERE proposal_id = ?", (made["proposal_id"],)
        ).fetchone()
    return made, {row["path"] for row in json.loads(listed)}


def commit(root, made):
    return govern(root, operation="commit", proposal_id=made["proposal_id"])


@pytest.fixture
def sealed(stored, writer):  # noqa: F811
    """A page with its file and one that waits for its file."""
    write.commit(writer, put(SEEN, body("Seen")))
    write.commit(writer, put(LAGGING, body("Lagging")))
    (stored / SEEN).parent.mkdir(parents=True, exist_ok=True)
    (stored / SEEN).write_bytes(body("Seen"))
    return stored


def test_a_file_that_arrives_or_goes_missing_does_not_void_a_proposal(sealed):
    """Defect: the commit was refused as stale when the file of a saved page arrived after the proposal."""
    made, listed = propose(sealed, 0)
    assert listed == {SEEN, LAGGING}
    (sealed / LAGGING).write_bytes(body("Lagging"))
    (sealed / SEEN).unlink()
    commit(sealed, made)


def test_an_older_file_does_not_decide_what_a_proposal_binds(sealed):
    (sealed / LAGGING).write_bytes(body("Lagging", "An older text."))
    made, _listed = propose(sealed, 0)
    (sealed / LAGGING).write_bytes(body("Lagging"))
    commit(sealed, made)


@pytest.mark.parametrize("change", ["edited", "added", "deleted"])
def test_a_page_that_changes_in_the_store_voids_a_proposal(sealed, writer, change):  # noqa: F811
    """The change is saved during the request that commits, after that request pinned its own view of the store."""
    made, _listed = propose(sealed, 0)
    changes = {
        "edited": put(LAGGING, body("Lagging", "Another text.")),
        "added": put("Knowledge Base/Notes/Sealed/Third.md", body("Third")),
        "deleted": write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(SEEN),)),
    }
    with read.request_snapshot(sealed):
        write.commit(writer, changes[change])
        with pytest.raises(GovernanceError) as refused:
            commit(sealed, made)
    assert refused.value.code == "STALE_GOVERNANCE_POLICY"


def test_opening_a_page_that_waits_for_its_file_counts_as_widening(sealed):
    """Defect: a rule that opened such a page was reported as a narrowing of no page."""
    commit(sealed, propose(sealed, 0)[0])
    (sealed / SEEN).unlink()
    made, listed = propose(sealed, 6)
    assert listed == {SEEN, LAGGING}
    assert (made["consequences"]["direction"], made["consequences"]["widened"]) == ("widening", 2)


def test_a_file_that_the_store_holds_no_page_for_neither_counts_nor_stops_a_proposal(sealed):
    """Such as the file of a deleted page that waits for its removal. No reader gets it."""
    (sealed / "Knowledge Base/Notes/Sealed/Stray.md").write_bytes(body("Stray"))
    made, listed = propose(sealed, 0)
    assert listed == {SEEN, LAGGING}
    commit(sealed, made)


def test_an_escalation_is_bound_to_the_stored_text_and_not_to_an_older_file(sealed):
    (sealed / LAGGING).write_bytes(body("Lagging", "An older text."))
    assert tokens.content_fingerprint(sealed, LAGGING) == hashlib.sha256(body("Lagging")).hexdigest()

"""In store mode, the check judges the page's file: a relations block is no damage, and a damaged text names the store's page.

The vault is the store suite's migrated vault; the data is invented.
"""

# Fixtures imported from the sibling test modules are redefined by each test's arguments.
# ruff: noqa: F811

from __future__ import annotations

import hashlib
import sys

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_projector import commit, projecting  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401

from evermatter import adopt, original_fixity
from evermatter.vault_store import read, relationship_files, relationships, write

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="The offline-owner lease is Linux-only")

SOURCE = "Knowledge Base/Sources/Gauge survey.md"
OTHER = "Knowledge Base/Sources/Lamp survey.md"


@pytest.fixture(autouse=True)
def _fixity_on(monkeypatch):
    monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", raising=False)


def _page(title, original_path, text):
    planned = {"title": title, "original_path": original_path,
               "original_sha256": hashlib.sha256(text.encode()).hexdigest(), "original_bytes": len(text)}
    return adopt.render_text_source(planned, text, date_iso="2026-11-01", collection=None).encode()


def _relate(stored, writer):
    """Save one relationship between the two Sources, which gives each file a relations block at the next projection."""
    with read.snapshot(stored) as view:
        gauge, lamp = (relationships.page_reference(view.page_meta(rel).frontmatter_json) for rel in (SOURCE, OTHER))
    commit(writer, relationship_change=relationships.Change(
        actor="owner",
        identities=(relationships.UnitIdentity("gauge-unit", SOURCE, "gauge", gauge),
                    relationships.UnitIdentity("lamp-unit", OTHER, "lamp", lamp)),
        added=(relationships.Relationship("link", "gauge-unit", "supports", "lamp-unit"),)))


@pytest.mark.parametrize("verified_before", (True, False), ids=("verified before", "never verified"))
def test_a_relationship_between_two_text_sources_is_no_damage(stored, writer, projecting, verified_before):
    """Catches a check that takes the relations block below the closing fence for a change of the original text."""
    write.commit(writer, put(SOURCE, _page("Gauge survey", "Notes/gauge-survey.md", "The river rose overnight.\n")))
    write.commit(writer, put(OTHER, _page("Lamp survey", "Notes/lamp-survey.md", "Two lamps are out.\n")))
    projecting.run_pass()
    if verified_before:
        original_fixity.walk(stored)
        assert original_fixity.run_pass(stored).outcomes == {"verified": 2}
    _relate(stored, writer)
    projecting.run_pass()
    for rel in (SOURCE, OTHER):
        assert relationship_files.BLOCK_MARKER in (stored / rel).read_bytes(), "the projector wrote no block"

    original_fixity.walk(stored)
    assert original_fixity.run_pass(stored).outcomes == {"verified": 2}
    assert original_fixity.attention_findings(stored) == ([], None)


def test_a_line_added_to_a_store_owned_text_source_routes_to_the_store_s_page(stored, writer):
    text = "Meeting notes from the gauge survey.\nThe river rose overnight.\n"
    page = _page("Gauge survey", "Notes/gauge-survey.md", text)
    write.commit(writer, put(SOURCE, page))
    (stored / SOURCE).write_bytes(page)  # as the projector writes the stored page
    original_fixity.walk(stored)
    original_fixity.run_pass(stored)

    (stored / SOURCE).write_bytes(page + b"An afterthought typed below the fence.\n")
    assert original_fixity.run_pass(stored, budget=0).outcomes == {"corrupt_no_copy": 1}

    [finding], _coverage = original_fixity.attention_findings(stored)
    assert finding.meta["route"] == [{"source": "vault_store", "path": SOURCE},
                                     {"source": "import_again", "path": "Notes/gauge-survey.md"}]

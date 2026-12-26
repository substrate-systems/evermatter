"""Under a read view, vocabulary registries are admitted as the same caller admits them without the view.

Each case runs over files and over canonical store rows under a bound store writer, as the service runs it.
"""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811

from __future__ import annotations

import pytest
from _vault_backend import backend_writer, prepare_vault, write_page
from _vault_backend import coordinator_url as coordinator_url  # noqa: F401
from _vault_backend import vault_backend as vault_backend  # noqa: F401
from test_connector_boundary import configured_boundary  # noqa: F401
from test_private_vocabulary_instances import SCOPE, private_instances  # noqa: F401
from test_read_views import MEMORY_SCOPE, TEXT, VIEW, _commit_of

from evermatter import commands, guarded_notes
from evermatter.governance import principal

pytestmark = pytest.mark.timeout(600)

VAULT_TYPE = "harbour-position"
VAULT_STATUS = "bench-checked"
PAGE = "Knowledge Base/Notes/Harbour Positions/harbour-probe.md"


def test_a_connector_client_under_a_view_reads_and_writes_with_the_vault_registries(private_instances, vault):
    """Registry admission that hands the store a principal other than the one its writer serves, so a client whose
    admission reads release levels (configured registry instances) fails every view call in store mode."""
    (vault / "Knowledge Base/_Governance/scopes/memory.yaml").write_text(
        f'governance_version: 1\nid: {MEMORY_SCOPE}\npaths: ["Notes/Harbour Positions/**"]\nserves_view: {VIEW}\n',
        encoding="utf-8")
    full = private_instances("full")
    with principal.request_scope(full):
        for subject, upsert in (
            ("statuses", {VAULT_STATUS: {"attributes": {"class": "pending"}}}),
            ("note-types", {VAULT_TYPE: {"label": "Harbour position", "description": "A synthetic position note.",
                                         "attributes": {"role": "compiled", "folder": "Notes/Harbour Positions"}}}),
        ):
            inspected = commands.op_schema_memory(vault, "inspect", subject=subject)
            saved = commands.op_schema_memory(vault, "save", subject=subject, expected_hash=inspected["content_hash"],
                                              why="Declare a synthetic vocabulary entry.", proposal={"upsert": upsert})
            assert "error" not in saved, saved
    body = f"---\ntype: {VAULT_TYPE}\nstatus: {VAULT_STATUS}\n---\n\n# Harbour probe\n\nThe tide shifts.\n".encode()
    prepare_vault(vault)
    write_page(vault, PAGE, body)
    (vault / PAGE).parent.mkdir(parents=True, exist_ok=True)
    (vault / PAGE).write_bytes(body)

    arguments = {"title": "Harbour tide position", "note_type": VAULT_TYPE, "text": TEXT}
    with principal.request_scope(full.with_read_view(VIEW)):
        with backend_writer(vault):
            read = guarded_notes.op_read_guarded_note(vault, path=PAGE)
            preview = guarded_notes.op_create_guarded_note(vault, **arguments, validate_only=True)
        assert (read["status"], read["status_class"]) == (VAULT_STATUS, "pending"), read
        assert "draft_token" in preview, preview
        with backend_writer(vault):
            created = guarded_notes.op_create_guarded_note(vault, **_commit_of(arguments, preview))
    assert created["path"].startswith("Knowledge Base/Notes/Harbour Positions/"), created


def test_a_restricted_client_under_a_view_keeps_its_own_registry_refusal(private_instances, vault):
    """Registry admission that drops the view by reaching for the owner, which opens a private overlay to a
    restricted client as soon as it sends a view."""
    from evermatter import entity_types
    from evermatter.vocabulary import contract, instances

    full, limited = private_instances("full"), private_instances("limited")
    with principal.request_scope(full):
        inspected = commands.op_schema_memory(vault, "inspect", subject="entity-types", registry_scope=SCOPE)
        saved = commands.op_schema_memory(
            vault, "save", subject="entity-types", registry_scope=SCOPE, expected_hash=inspected["content_hash"],
            why="Register a private entity type.", proposal={"upsert": {"depot": {
                "label": "Depot", "guidance": "A synthetic place.", "parent": "concept",
                "attributes": {"folder": "Depots"}}}},
        )
        assert saved["valid"], saved
    prepare_vault(vault)
    private = instances.select(vault, entity_types.SPEC, SCOPE)
    refused = {"subject": "entity-types", "available": False, "reason": "audience_restricted"}
    for who, expected in ((full, None), (full.with_read_view(VIEW), None), (limited, refused),
                          (limited.with_read_view(VIEW), refused)):
        with principal.request_scope(who), backend_writer(vault):
            assert contract.admission_refusal(vault, private) == expected, who

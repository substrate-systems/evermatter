"""The counts of the vocabulary block are read once for each state of the graph.

A start-up reply asks for the same counts each time, and each count scans the stored rows of the whole vault.
"""

from __future__ import annotations

from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixture's dependency
)
from test_vault_store_migration import vault  # noqa: F401 - the store fixture's dependency
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_rederive import project, store_writer

from evermatter import semantic_language_registry
from evermatter.governance.principal import library_scope, request_scope
from evermatter.vault_store import write
from evermatter.vocabulary import registry, usage

BODY = "---\ntitle: {name}\n---\n# {name}\n\n## Rules\n\n- [constraint] Keep the lamp of {name} lit. ^lamp\n"


def _write(bound, root, name: str) -> None:
    page = write.PagePut(f"Knowledge Base/Notes/{name}.md", BODY.format(name=name).encode())
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "notes", puts=(page,)))
    project(bound, root)


def test_a_count_is_read_again_only_after_a_write_and_never_told_to_a_guest(stored, monkeypatch) -> None:  # noqa: F811
    read: list[str] = []
    keep = usage._keep_counted
    monkeypatch.setattr(
        usage, "_keep_counted", lambda root, token, sql, rows: (read.append(sql), keep(root, token, sql, rows)),
    )
    restrict_external(stored, 'paths: ["Knowledge Base/Notes/Secret/**"]')
    snapshot = registry.load(semantic_language_registry.CATEGORY_SPEC, stored)

    def counted() -> int | None:
        return usage.categories(stored, snapshot).count("constraint")

    with store_writer(stored) as bound, library_scope():
        _write(bound, stored, "North pier")
        first, again = counted(), counted()
        reads = len(read)
        with request_scope(EXTERNAL):
            guest = usage.categories(stored, snapshot)
        _write(bound, stored, "South pier")
        after_a_write = counted()

    assert (first, again, reads) == (1, 1, 1)
    assert (guest.available, guest.reason) == (False, "audience_restricted")
    assert (after_a_write, len(read)) == (2, 2)

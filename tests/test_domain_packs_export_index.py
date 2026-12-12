"""A pack with repeated links resolves its distinct full references in one indexed batch."""

from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401

from evermatter import memory_refs
from evermatter.domain_packs import export as pack_export
from evermatter.domain_packs import format as pack_format
from evermatter.governance.principal import library_scope
from evermatter.vault_store import read, write


@library_scope()
def test_export_resolves_repeated_full_refs_in_one_indexed_batch(stored, writer):  # noqa: F811
    guide = "Knowledge Base/Skills/fixture-guide/SKILL.md"
    targets = {
        "helper": "00000000-0000-4000-8000-000000000221",
        "examples": "00000000-0000-4000-8000-000000000222",
    }
    selection = [{"ref": guide, "id": "guide"}]
    for name, identity in targets.items():
        path = f"Knowledge Base/Skills/fixture-{name}/SKILL.md"
        skill = f"---\nname: fixture-{name}\ndescription: Help with examples.\nexomem_id: {identity}\n---\n\nHelp with examples.\n"
        write.commit(writer, put(path, skill.encode()))
        selection.append({"ref": path, "id": name})
    repetitions = 24
    links = "".join(f"See [[{memory_refs.memory_ref(identity)}#Example|{name}]].\n" for name, identity in targets.items())
    body = "---\nname: fixture-guide\ndescription: Review examples.\n---\n\n" + links * repetitions
    write.commit(writer, put(guide, body.encode()))
    arguments = {"pack_id": "fixture", "version": "1.0.0", "title": "Example pack", "description": "Review examples.",
                 "surface": "local", "skills": selection}

    statements = []
    with read.request_snapshot(stored), read.snapshot(stored) as snapshot:
        snapshot.connection.set_trace_callback(statements.append)
        try:
            result = pack_export.export(stored, **arguments)
        finally:
            snapshot.connection.set_trace_callback(None)
    assert not result["refused"], result
    if not result["written"]:
        result = pack_export.export(stored, **arguments, accept=[item["id"] for item in result["listed"]])
    assert result["written"], result
    exported = pack_format.read_zip((stored / result["path"]).read_bytes()).part("guide").body
    for name in targets:
        assert exported.count(f"[[@{name}#Example|{name}]]") == repetitions

    lookups = [sql for sql in statements if "exomem_id" in sql and any(identity in sql for identity in targets.values())]
    assert len(lookups) == 1 and all(identity in lookups[0] for identity in targets.values()), lookups

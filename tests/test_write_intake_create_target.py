"""A dead create needs a fixed target and authoritative absence before a resend is safe."""

from test_collection_store_writer import manifest_text
from test_governance_egress import _external
from test_write_intake import _command, _remember_kwargs, _send

from evermatter import commands, write_intake_target
from evermatter.governance.principal import local_owner_principal, request_scope


def test_create_absence_uses_the_note_draft_destination(vault):
    command = _command("remember")
    leaf = _remember_kwargs(vault, 71)
    custody = commands.save_custody(command, leaf)

    with request_scope(local_owner_principal(surface="mcp")):
        assert write_intake_target.check(vault, custody, leaf) == "unknown"
        assert write_intake_target.check(vault, custody, leaf, allow_create_absence=True) == "absent"
        unfrozen = {**leaf, "draft_token": None}
        assert write_intake_target.check(vault, custody, unfrozen, allow_create_absence=True) == "unknown"
    with request_scope(_external()):
        assert write_intake_target.check(vault, custody, leaf, allow_create_absence=True) == "unknown"

    saved = _send(command, vault, leaf)
    assert (vault / saved["path"]).is_file()
    with request_scope(local_owner_principal(surface="mcp")):
        assert write_intake_target.check(vault, custody, leaf, allow_create_absence=True) == "unknown"


def test_file_collection_absence_requires_the_manifest_and_its_portable_name_to_be_free(vault):
    path = "Knowledge Base/Records/New ledger/_collection.md"
    leaf = {"action": "create", "manifest_path": path, "manifest_text": manifest_text(), "why": "create ledger"}
    custody = commands.save_custody(_command("record_memory"), leaf)
    with request_scope(local_owner_principal(surface="mcp")):
        assert write_intake_target.check(vault, custody, leaf, allow_create_absence=True) == "absent"
        alias = vault / path.replace("New ledger", "New Ledger")
        alias.parent.mkdir(parents=True, exist_ok=True)
        alias.write_text(leaf["manifest_text"])
        assert write_intake_target.check(vault, custody, leaf, allow_create_absence=True) == "unknown"

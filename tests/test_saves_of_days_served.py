"""What was kept on a day, asked of a served memory whose pages stand in the store, after real saves there."""

from __future__ import annotations

import json
from pathlib import Path

from test_managed_collections_migration import coordinator_url as coordinator_url  # noqa: F401 - the fixture, by name
from test_vault_store_migration import vault as vault  # noqa: F401 - the fixture, by name
from test_vault_store_read_write import stored as stored  # noqa: F401 - the fixture, by name
from test_vault_store_served import call, commit
from test_vault_store_served import service as service  # noqa: F401 - the fixture, by name

from evermatter import commands
from evermatter.governance.principal import library_scope
from evermatter.vault_store import write

KILN, GLAZING = (f"Knowledge Base/Notes/Insights/{name}.md" for name in ("Kiln", "Glazing"))


def test_the_facts_of_a_day_follow_the_pages(stored, service) -> None:  # noqa: F811
    """The head that a save writes into the log finds the fact again, whatever happened to its page since.

    The log of this memory has no line of dashes under its head, so its new entries stand at its end.
    """
    for number, (path, other) in enumerate(((KILN, GLAZING), (GLAZING, KILN)), 1):
        commit(stored, puts=(write.PagePut(path, (
            f"---\ntype: insight\nstatus: active\nexomem_id: 00000000-0000-4000-8000-{number:012d}\n---\n\n"
            f"# {Path(path).stem}\n\nSee [[{other.removesuffix('.md')}]].\n").encode()),))

    def fact(operation: str, path: str = KILN, **fields) -> dict:
        return call(stored, "observe_memory", path=path, operation=operation, **fields)

    def guards(unit_ref: str) -> dict:
        with library_scope():
            found = commands.read_memory_stored(stored, path=KILN, unit_ref=unit_ref)
        return {"unit_ref": unit_ref, "expected_hash": found["parent"]["content_hash"],
                "expected_fingerprint": found["unit"]["fingerprint"]}

    refs = {}
    for text in ("Fire it slowly.", "Open it cold.", "Glaze it twice.", "Stack it loosely."):
        refs[text] = fact("add", category="rule", content=text, response_detail="full")["unit_ref"]
    fact("update", **guards(refs["Fire it slowly."]), category="rule", content="Fire it overnight.", reason="Correct it.")
    fact("remove", **guards(refs["Open it cold."]), reason="It was wrong.")
    fact("move", GLAZING, unit_ref=refs["Glaze it twice."], reason="It belongs there.")

    said = call(stored, "inspect_saved_days")

    assert ": 3 facts and 3 rows kept, 1 thing since removed" in said["outcome"], said
    names = [(item["did"], item.get("name")) for item in said["items"] if item["kind"] == "fact"]
    assert sorted(names, key=str) == sorted([
        ("kept", "Fire it overnight."), ("kept", "Stack it loosely."), ("since removed", None),
        ("kept", "a fact, no longer found under Kiln")], key=str)
    assert "Open it cold" not in json.dumps(said)

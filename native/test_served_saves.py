"""The engine plans, commits and answers a save as Python does, seen from the service's own door.

`write_conformance --candidate served` serves each case twice: by Python, and by Python's door with the engine behind it.
It compares every row, file, log line and reply. What the engine does otherwise by design is declared there, by field.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:benchmarks pytest native/test_served_saves.py``.
"""

from __future__ import annotations

import json
import os
import pickle
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from write_conformance import cli, served  # noqa: E402
from write_conformance.cases import OF_A_FILE  # noqa: E402

from evermatter import save_audit  # noqa: E402

pytestmark = [
    pytest.mark.timeout(2700),  # `edit_note` has many cases, and CI runs three other tests beside them
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]


#: What Python also keeps in one layout. In a nested vault, a page outside the knowledge folder has the title that a link
#: names. In a root vault, a page that comes back takes a number where another page has its name.
ALSO = {("save_episode", "nested"): {"Python: add_observation page_unported"},
        ("manage_memory_file/bin", "root"): {"side_file"}}
#: A case of the command in which the engine makes each save. Another case has a reason that would hide one that goes back.
CORE = {"manage_memory_file/append": "manage_memory_file/append_archived"}


@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize(("command", "python_keeps"), [
    # A case in which another writer leaves a page, or cites a source of a class, hands saves back; so do its other steps.
    ("add_observation", {"args_unported", "move_pending", "name_unresolved", "not_owner", "page_unported", "registry_skew",
                         "Python: create_note page_unported", "Python: edit_note page_unported",
                         "Python: save_source args_unported", "Python: schema_memory args_unported"}),
    # So does a page that states a relation to the note which no registry holds, whoever wrote it.
    # And one that would take a class by a relation of the vault.
    ("create_note", {"args_unported", "class_scope", "derivation_behind", "page_unported", "vault_layout",
                     "Python: add_observation page_unported", "Python: add_observation registry_skew",
                     # A title or a tag with a tab in it.
                     "Python: edit_note args_unported", "Python: supersede_note args_unported",
                     # The categories and relations of a vault's own.
                     "Python: save_source args_unported", "Python: schema_memory args_unported"}),
    # A page that becomes one whose relations are reviewed stays with Python. So do a new method, and a new note that
    # relates to a collection, and a new relation to a page without an id.
    ("edit_note", {"args_unported", "derivation_behind", "name_unresolved", "not_owner", "page_unported",
                   "vault_layout", "Python: add_observation page_unported",
                   "Python: connect_memory vault_layout", "Python: create_note args_unported",
                   "Python: create_note page_unported", "Python: create_note vault_layout",
                   "Python: save_source args_unported"}),
    # An older page that another writer left, or that names pages already, stays with Python, and so does an entity. The
    # index pages do not count such a page, so the next new note is Python's too, also one that replaces a sound page.
    ("supersede_note", {"args_unported", "derivation_behind", "name_unresolved", "not_owner", "page_unported", "vault_layout",
                        "Python: create_note vault_layout", "Python: save_source args_unported"}),
    ("save_episode", {"args_unported", "derivation_behind", "registry_skew", "Python: add_observation args_unported",
                      # Another writer's page comes or goes in the meantime.
                      "Python: add_observation registry_skew", "Python: save_source args_unported"}),
    ("add_record", {"args_unported", "path_held"}),  # one case asks for a new collection in a folder that has one
    ("edit_record", {"args_unported"}),
    ("add_plan_item", {"args_unported", "registry_skew"}),
    ("edit_plan_item", set()),
    ("change_records", {"args_unported", "Python: add_record args_unported"}),
    # Each part of `OF_A_FILE` has a vault of its own. In all of them, an access policy goes to Python.
    # A second append of as many bytes on one day, a page without a header, a source, and the index.
    ("manage_memory_file/append", {"args_unported", "governance", "name_unresolved", "not_owner", "page_unported",
                                   "Python: create_note vault_layout", "Python: save_source args_unported"}),
    # A page that moves onto another one, and one that a file beside the store links to. The page that another writer left in
    # the middle of a save makes the next new note Python's.
    ("manage_memory_file/move", {"args_unported", "case_twin", "governance", "page_unported",
                                 "Python: create_note derivation_behind", "Python: create_note registry_skew",
                                 "Python: create_note vault_layout"}),
    # A delete that Python refuses, a link that came in between, an entity, and a compiled note that comes back.
    # `save_source` stands here and in most rows for one reason: the cases keep a source of the kind "letter". That word is
    # another name of the kind "correspondence", and the engine takes a kind by its own key alone (`source::original::read`).
    ("manage_memory_file/bin", {"args_unported", "dependents", "governance", "name_unresolved", "page_unported",
                                "Python: create_note vault_layout", "Python: save_source args_unported"}),
    # A classification that changes nothing is answered without a save. A new note that cites classed pages is Python's, and
    # so is the registry of the classes.
    ("manage_memory_file/classify", {"answered", "args_unported", "governance", "name_unresolved", "page_unported",
                                     "Python: create_note class_scope", "Python: create_note vault_layout",
                                     "Python: save_source args_unported", "Python: schema_memory args_unported"}),
])
def test_a_save_of_the_engine_stores_and_answers_what_python_does(
    command: str, python_keeps: set[str], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """A row, a file or a field of the answer that the engine gets wrong, and a call that it hands back for a new reason."""
    chosen, (command, _, part) = command, command.partition("/")
    cases = [word for case in OF_A_FILE[part] for word in ("--case", case.id)] if part else ["--command", command]
    assert cli.main(["--candidate", "served", *cases, "--layout", layout, "--out", str(tmp_path)]) == 0, \
        "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = board["layouts"][layout]["commits"]
    by_core = made.pop("core")
    # The log outgrows its page after so many saves. Python makes the move, the delete, the return or the classification
    # that starts its next page, and the engine every other such save.
    is_rotated = {f"Python: {command} log_rotation"} if part not in {"", "append"} else set()
    # The one save that may be late (`score._MAY_BE_LATE`) is the engine's on a fast machine and Python's on a slow one.
    is_late = {"Python: create_note deadline"} if chosen == "create_note" else set()
    assert {name.removeprefix(f"Python: {command} ") for name in {*made} - is_rotated - is_late} \
        == python_keeps | ALSO.get((chosen, layout), set())
    if chosen in CORE:
        steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
        assert {step["python_made"] for step in steps if (step["at"][0], step["says"]) == (CORE[chosen], "saved")} == {None}
    # The daily audit judges the same saves from the store and the journal alone, and Python's own pages beside them.
    # A fixture in which the engine hands every save back has none to judge.
    audits = board["audits"].values()
    for audit in audits:
        assert (audit["saves_unread"], audit["python"]["rows"]["different"]) == ({}, 0), (audit["examples"], audit)
        assert audit["state"] in (save_audit.SOUND if audit["saves"] else (save_audit.NO_SAVES,)), (audit["examples"], audit)
    assert sum(sum(audit["saves"].values()) for audit in audits) == by_core > 0
    assert any(audit["saves"].get(command) and audit["commands"][command]["rows"]["checked"] for audit in audits)


def test_each_engine_save_exposes_another_wrong_write_count_in_a_root_vault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Replay the actual captures with one extra tick per engine save, including saves that owe no tick."""
    from write_conformance.score import score

    from evermatter import due_state, save_route
    from evermatter.stored_rows import Address

    cases = (
        "add_observation/plain", "create_note/plain", "edit_note/replace_text", "supersede_note/plain",
        "save_episode/new_and_revised", "add_record/plain", "edit_record/plain", "add_plan_item/plain",
        "edit_plan_item/plain", "change_records/retract", "manage_memory_file/append", "save_source/plain",
        "save_evidence/plain_text", "connect_memory/each_type", "schema_memory/binding_no_domain", "manage_packs/collection",
    )
    selection = [arg for case in cases for arg in ("--case", case)]
    code = cli.main(["--candidate", "served", "--layout", "root", *selection, "--out", str(tmp_path)])
    reference, candidate = [pickle.loads((tmp_path / "root" / "open" / f"{side}.pickle").read_bytes())
                            for side in ("reference", "candidate")]
    due = Address("state", "file", (due_state.STATE_FILENAME,))
    ledger = Address("state", "file", (due_state.EMISSION_FILENAME,))
    for twin in (reference, candidate):
        assert json.loads(twin["opening"][due][0])["categories"]

    # Keep the error across reads and hand-backs. Every later tick widens the same discrepancy.
    original = candidate["opening"].get(ledger)
    seeded = {}
    for step in candidate["steps"]:
        changed = step["changed"]
        original = changed.get(ledger, original)
        if step["python_made"] is None:
            seeded[step["at"]] = step["routed"]
        elif ledger not in changed or not seeded:
            continue
        assert original is not None
        section = json.loads(original[0])
        section["writes"] += len(seeded)
        changed[ledger] = (json.dumps(section).encode(),)

    replay = score("open", reference, candidate, "served")
    caught = {tuple(step.at) for step in replay.steps if any(
        diff.cls == "state.bytes.writes:value" and due_state.EMISSION_FILENAME in diff.example for diff in step.diffs
    )}
    assert caught == set(seeded)
    assert set(seeded.values()) == set(save_route.commands())
    assert len(seeded) > 1
    assert code == 0, "\n".join(capsys.readouterr())

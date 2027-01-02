"""What the check of each save says of the saves that the engine just made (`evermatter.save_check`).

`tests/test_save_check.py` has the store's own writer in the place of the engine. Here the engine makes a save of each kind
that a switch lets through, in the oracle's service. The check reads the live store right after the commit: Python has not
followed the save, and the store's thread has taken no turn, so what they derive is not there yet. Then the same save is
judged once more with another value in its request, as if the engine had stored what nobody asked for.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:benchmarks pytest native/test_saves_right_after.py``. Run as a program, the file is the oracle's child.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))

from write_conformance import cli, served  # noqa: E402

from evermatter import save_audit, save_route, save_state_accept  # noqa: E402

pytestmark = [
    pytest.mark.timeout(1200),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]

#: Where the oracle's child leaves what the checks said, a line for each save.
TOLD = "EVERMATTER_TEST_CHECKS"
#: The cases of each group of saves, as `_group` puts them. Each group has a store and a time limit of its own.
CASES = {
    "edits of a page": (
        "edit_note/replace_text", "edit_note/replace_section", "edit_note/sections", "edit_note/set_tags",
        "edit_note/set_tags_spelled", "edit_note/set_fields", "edit_note/fields_values", "edit_note/fields_old_forms",
        "edit_note/fields_reviewed", "edit_note/fields_names"),
    "edits of an observation": (
        "edit_note/edit_observation", "edit_note/edit_each_form", "edit_note/claim_by_claim",
        "edit_note/supersede_observation", "edit_note/supersede_what_a_line_says", "edit_note/supersede_by_name"),
    "links of an observation": ("edit_note/link_claim", "edit_note/links_of_a_line", "edit_note/links_of_a_claim"),
    "Entities and suggested relations": ("connect_memory/each_type", "connect_memory/related", "connect_memory/accepted"),
    "other saves": (
        "add_observation/plain", "add_observation/linked", "create_note/plain", "create_note/linked", "supersede_note/plain",
        "save_episode/new_and_revised", "add_record/plain", "edit_record/plain", "add_plan_item/plain", "edit_plan_item/plain"),
    "kept texts and files": (
        "save_source/plain", "save_source_file/plain", "save_evidence/plain_text", "save_evidence_file/rows"),
    "files and packs": (
        "manage_memory_file/delete_plain", "manage_memory_file/move", "manage_memory_file/classify", "manage_packs/skill"),
    "registries and bindings": ("schema_memory/forms", "schema_memory/binding"),
}
#: The arguments whose text a page gets, and those whose values a row gets.
TEXTS, VALUES = ("text", "content", "new_text", "summary"), ("item", "changes", "fields")
#: The argument of each operation of the write door that names what the save does: which page goes, comes back or gets a name,
#: which class it gets, what the pack holds, and for a registry why it changed, which text its caller had read, and what is bound.
NAMED = {"files.delete": "path", "files.recover": "trash_path", "files.move": "new_path", "files.classify": "sensitivity",
         "pack.export": "selection", "connections.create_entity": "name", save_state_accept.OPERATION: "requested_relation",
         "schema.save": "why", "schema.restore": "expected_hash", "schema.bind_project": "project",
         "schema.unbind_project": "target"}


def _accepted() -> set[tuple[str, str]]:
    """Each kind of save that the owner of this release can send to the engine."""
    kept = save_route.not_ready()
    return {(command, operation) for command in save_route._OPEN for operation in save_route._operations(command)
            if operation not in kept.get(command, ())}


def _group(command: str, operation: str) -> str:
    if command == "connect_memory":
        return "Entities and suggested relations"
    if operation in ("link_observation", "edit_observation links"):
        return "links of an observation"
    if command in ("save_source", "save_evidence"):
        return "kept texts and files"
    if command == "schema_memory":
        return "registries and bindings"
    if operation in NAMED:
        return "files and packs"
    if command != "edit_note":
        return "other saves"
    return "edits of an observation" if operation.endswith("_observation") else "edits of a page"


@pytest.mark.parametrize("group", CASES)
def test_the_check_calls_each_kind_right_and_finds_one_wrong_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, group: str,
) -> None:
    """Catches a check that takes a command from its owner for a right save of the engine, because it reads what is not
    derived yet or does not read the engine's journal or outcome as they are, and one that is blind for a kind of save. A
    release that opens another operation has to add a case of it here."""
    told, accepted = tmp_path / "checks.jsonl", _accepted()
    assert {command for command, _ in accepted} == {*save_route._OPEN}
    wanted = {kind for kind in accepted if _group(*kind) == group}
    commands = {command for command, _ in wanted}

    def child(arguments: list[str], log: Path, seed: str, seconds: int = cli.CHILD_SECONDS) -> None:
        with log.open("w", encoding="utf-8") as said:
            ended = subprocess.run(  # noqa: S603 - this file, with the oracle's own arguments
                [sys.executable, __file__, *arguments], env={**os.environ, "PYTHONHASHSEED": seed, TOLD: str(told)},
                stdout=said, stderr=said, timeout=seconds, check=False)
        assert ended.returncode == 0, "\n".join(log.read_text(encoding="utf-8").splitlines()[-25:])

    monkeypatch.setattr(cli, "_child", child)
    cli.run_fixture("open", "root", [*CASES[group]], cli.SERVED, tmp_path)
    saves = [json.loads(line) for line in told.read_text(encoding="utf-8").splitlines()]
    assert {(save["command"], save["operation"]) for save in saves} >= wanted
    for save in saves:
        right = save["right"]
        assert (right["differences"], right["withdrawn"], save["switched"]) == ([], {}, []), save
        assert (right["waiting"], right["saves_unread"], right["never_judged"], right["history_damaged_at"]) == (0, {}, {}, []), save
    # The name of an operation begins with its command (`save_audit.operation_of`).
    assert {save["command"] for save in saves
            if any(share["judged"] for name, share in save["right"]["judged_by_request"].items()
                   if name.partition(" ")[0] == save["command"])} >= commands
    planted = [save for save in saves if save["wrong"]]
    assert {save["command"] for save in planted} >= commands
    for save in planted:
        wrong = save["wrong"]
        assert wrong["state"] == save_audit.DIFFERENT and {each["command"] for each in wrong["differences"]} == {save["command"]}, save
        assert ([*wrong["withdrawn"]], save["switched_then"]) == ([save["command"]], [[[save["command"]], "off"]]), save


# --- the oracle's child -----------------------------------------------------------------------


def another(value: Any) -> Any:
    """A value of the same type that nobody asked for."""
    if isinstance(value, str):
        try:
            return (dt.date.fromisoformat(value) + dt.timedelta(days=1)).isoformat()
        except ValueError:
            return f"{value} not so"
    if isinstance(value, bool):
        return not value
    if isinstance(value, list):
        return [another(value[0]), *value[1:]] if value else ["not asked"]
    return value + 1


def spoiled(request: dict[str, Any]) -> dict[str, Any] | None:
    """The request with one value changed, or None where it has none that this file changes."""
    if (name := NAMED.get(request.get("operation", ""))) is not None:
        given = request["arguments"]
        if name not in given:
            return None
        value = {**given[name], "title": another(given[name]["title"])} if name == "selection" else another(given[name])
        return {**request, "arguments": {**given, name: value}}
    for name in TEXTS:
        if isinstance(request.get(name), str):
            return {**request, name: another(request[name])}
    for name in VALUES:
        for field, value in (request.get(name) or {}).items():
            return {**request, name: {**request[name], field: another(value)}}
    if (tags := request.get("tags")) is not None:
        return {**request, "tags": another(tags)}
    if edits := request.get("edits"):
        return {**request, "edits": [spoiled(edits[0]), *edits[1:]]}
    return None


class Checks:
    """The check of each save, right after the engine's commit and before Python's part of it. Its record lies in the state
    of the vault only while it runs, because the oracle compares that state."""

    def __init__(self, twin: Any) -> None:
        from evermatter import media_brakes, save_check

        self.twin, self.vault = twin, twin.vault
        self.journals = twin.core.private / "journal"
        self.switched: list[Any] = []
        self.kept: bytes | None = None
        self.ask, twin.core.client.save = twin.core.client.save, self.save
        # The oracle's engine has its journals beside itself, and its commands stay on: the switch only says what it was told.
        save_audit.journals_of = lambda _vault: self.journals
        save_route.switch = lambda commands, value: self.switched.append([[*commands], value])
        # A busy machine must not leave a save unjudged here.
        save_check._is_short_of_memory = media_brakes.short_of_memory = lambda: False

    def save(self, command: str, args: dict[str, Any], **options: Any) -> Any:
        from evermatter import save_protocol
        from evermatter.governance.principal import owner_local_thread

        reply = self.ask(command, args, **options)
        if reply.status == save_protocol.SAVED:
            failed: list[BaseException] = []

            def judge() -> None:
                try:
                    self._judge(command, options["token"])
                except BaseException as error:  # noqa: BLE001 - raised below, in the thread of the oracle
                    failed.append(error)

            # As in the service, the check has a thread of its own, and nothing of the request that waits.
            checking = threading.Thread(target=owner_local_thread(judge))
            checking.start()
            checking.join()
            if failed:
                raise failed[0]
        return reply

    def _judge(self, command: str, token: str) -> None:
        journal = self.journals / f"{token}.jsonl"
        held = journal.read_bytes()
        lines = held.splitlines(keepends=True)
        # Where another writer came between, the engine began again and wrote its request again. The last one counts.
        at, request = [(at, line) for at, line in enumerate(map(json.loads, lines)) if "args" in line][-1]
        before = self.kept
        right, self.kept = self._checked(before)
        found = {"command": command, "operation": save_route._operation(command, request["args"]), "at": [*self.twin._at],
                 "right": right, "wrong": None, "switched": self.switched[:]}
        if (wrong := spoiled(request["args"])) is not None:
            self.switched.clear()
            try:
                lines[at] = json.dumps({**request, "args": wrong}, ensure_ascii=False).encode() + b"\n"
                journal.write_bytes(b"".join(lines))
                found["wrong"], _record = self._checked(before)
            finally:
                journal.write_bytes(held)
            found["switched_then"] = self.switched[:]
        self.switched.clear()
        with Path(os.environ[TOLD]).open("a", encoding="utf-8") as told:
            told.write(json.dumps(found, ensure_ascii=False) + "\n")

    def _checked(self, record: bytes | None) -> tuple[dict[str, Any], bytes]:
        """What the status says after a check that goes on from ``record``, and the record that it leaves. The counts are
        those of this one save."""
        from evermatter import save_check

        path = save_check._record_path(self.vault)
        if record is not None:
            path.write_bytes(json.dumps({**json.loads(record), "commands": {}, "found": [], "withdrawn": {}}).encode())
        while save_check.check_now(self.vault, stop=threading.Event()) == 0.0:
            pass
        status, left = save_check.status(self.vault), path.read_bytes()
        path.unlink()
        return status, left


def _install(twin: Any) -> None:
    INSTALL(twin)
    Checks(twin)


INSTALL = served.Served.install

if __name__ == "__main__":
    from write_conformance import child as oracle
    from write_conformance.sources import START

    from evermatter import kbdir

    build = oracle._places

    def placed(work: Path, vault: Path) -> Any:
        """The disk has the machine's time and the saves have the one of the steps, as `child._audited` says of it."""
        for settings in (vault / kbdir.managed_join("_Schema")).rglob("*"):
            os.utime(settings, (START.timestamp(), START.timestamp()))
        return build(work, vault)

    with mock.patch.object(oracle, "_places", placed), mock.patch.object(served.Served, "install", _install):
        raise SystemExit(oracle.main(sys.argv[1:]))

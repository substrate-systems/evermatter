"""The engine decides `pack.disable` and `pack.enable` as Python does them: each commit in its order, and the answer.

Python makes a switch in several commits and the save core makes one for a request, so no command commits these steps yet
(`src/packs/disable.rs`). This compares what the engine decides with what Python then writes: the record after each step,
the page and the log line of each skill, and the reply. Each case runs on a vault with a managed folder and on one without.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_pack_switch.py``
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from domain_pack_support import files_of, write_folder
from test_context_catalogue import _built
from test_note_plans import binary  # noqa: F401

from evermatter import init, kbdir, memory_refs, save_state_packs, temporal, vault, vault_skills
from evermatter import set_frontmatter_field as setter
from evermatter.cli_ops import OpError
from evermatter.domain_packs import collisions, operations, record, switch
from evermatter.domain_packs import disable as pack_disable
from evermatter.domain_packs import install as pack_install
from evermatter.domain_packs import plan as pack_plan
from evermatter.domain_packs.errors import PackError
from evermatter.governance.principal import library_scope
from evermatter.save_answer import BUSY_CODE

pytestmark = pytest.mark.timeout(400)

PACK = "tool-shelf"
OFF, ON = "pack.disable", "pack.enable"
_COLLECTION = (
    b"---\ntype: collection\ntitle: Tools\nsemantic_profile: records\ncollection_version: 1\nschema_version: 1\n"
    b"lifecycle: active\nitem_schema:\n  natural_key: [tool]\n  fields:\n    tool: {type: string, required: true}\n---\n\nTools.\n")


def pack(*skills: tuple[str, str]) -> dict[str, bytes]:
    """A pack with a collection and with these skills, each with the lines that its own file has for the status."""
    parts = "".join(f"  - {{id: {name}, kind: skill, file: skills/{name}/SKILL.md, path: Skills/{name}}}\n" for name, _ in skills)
    text = ("---\nname: {name}\ndescription: Use when the user asks about the {name}, größer or not.\n{status}---\n\n"
            "# The {name}\n\n1. Look in [[@tools]].\n")
    return {
        "pack.yaml": (f"pack_format: 1\nid: {PACK}\nversion: 1.0.0\ntitle: Tool shelf\ndescription: Keep the tools.\nparts:\n"
                      f"  - {{id: tools, kind: collection, file: tools.md, path: Records/Tools}}\n{parts}").encode(),
        "tools.md": _COLLECTION,
        **{f"skills/{name}/SKILL.md": text.format(name=name, status=status).encode() for name, status in skills},
    }


ONE = pack(("plane", "status: active\n"))
THREE = pack(("saw", "status: active\n"), ("adze", ""), ("plane", "status:\n"))


class Died(Exception):
    """The process ended here."""


class Bench:
    """One vault with a pack, and each call of the switch with what Python made of it."""

    def __init__(self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self._tmp, self._monkeypatch = root, tmp_path, monkeypatch
        self.calls: list[dict[str, Any]] = []
        self.expected: list[Any] = []
        self._copies = count()

    def install(self, files: dict[str, bytes], resolutions: dict | None = None) -> None:
        source = write_folder(self._tmp, files)
        plan = pack_plan.preview(self.root, source, resolutions, surface="local")
        pack_install.install(self.root, source, resolutions, plan["plan_id"], surface="local")

    def skill(self, name: str) -> Path:
        return self.root / kbdir.managed_join(f"Skills/{name}/SKILL.md")

    def edit(self, name: str, old: str, new: str) -> None:
        text = self.skill(name).read_text(encoding="utf-8")
        assert old in text
        self.skill(name).write_text(text.replace(old, new, 1), encoding="utf-8")

    def record(self, pack_id: str = PACK) -> Path:
        return self.root / record.record_rel(pack_id)

    def rewrite(self, change: Callable[[record.PackRecord], None]) -> None:
        held = record.read(self.root, PACK)
        change(held.installed())
        record.write(self.root, held)

    def status(self, name: str) -> Any:
        return vault.parse_frontmatter(self.skill(name).read_text(encoding="utf-8"))[0].get("status")

    def _pages(self, pack_id: str) -> dict[str, Any]:
        """Each skill's page, False for one that is gone, and None for one that may have moved."""
        entry, pages = record.read(self.root, pack_id).entry, {}
        for part in entry.parts.values() if entry else ():
            if part.kind != "skill" or part.target is None:
                continue
            if (page := self.root / part.target).exists():
                pages[part.target] = page.read_bytes().decode("utf-8")
            else:
                owners = memory_refs.owners_without_walk(self.root, memory_refs.memory_ref(part.skill_identity))
                pages[part.target] = False if owners == () else None
        return pages

    def _live(self) -> dict[str, list[str] | None]:
        """What the catalogue says of each skill's name, and None where Python could not tell."""
        _built(self.root).close()
        found = {}
        for page in (self.root / kbdir.managed_join("Skills")).rglob(vault_skills.SKILL_FILE):
            name = vault.parse_frontmatter(page.read_text(encoding="utf-8"))[0].get("name")
            named = collisions.live_skill_names(self.root, [name])
            found[name] = named.paths(name) if named.checked else None
        return found

    def call(self, operation: str, refused: str | None = None, *, dies_after: int | None = None, pack_id: str = PACK) -> dict[str, Any] | None:
        """Put one call to both. Python does it, up to its commit number ``dies_after``. ``refused`` is the engine's reason
        for a call that it leaves to Python."""
        action, copy = operation.removeprefix("pack."), self._tmp / f"copy-{next(self._copies)}"
        at = temporal.now()
        live = self._live() if operation == ON else {}
        shutil.copytree(self.root, copy)
        asked = {"root": str(copy), "action": action, "pack": pack_id, "pages": self._pages(pack_id), "live": live,
                 "at": temporal.stamp(at), "state": save_state_packs.state(self.root)}
        steps: list[dict[str, Any]] = []
        told: list[dict[str, Any]] = []
        write, set_field, plan_log = record.write, switch.set_frontmatter_field, setter.plan_log_writes

        def made(step: dict[str, Any]) -> None:
            steps.append(step)
            if len(steps) == dies_after:
                raise Died

        def writing(*arguments: Any) -> Any:
            written = write(*arguments)
            made({"record": self.record(pack_id).read_text(encoding="utf-8")})
            return written

        def logging(*arguments: Any, **more: Any) -> Any:
            told.append(more)
            return plan_log(*arguments, **more)

        def setting(root: Path, *, path: str, **more: Any) -> Any:
            before = (root / path).read_bytes()
            result = set_field(root, path=path, **more)
            page = (root / path).read_text(encoding="utf-8")
            made({"path": path, "before": hashlib.sha256(before).hexdigest(), "page": page,
                  "op": told[-1]["op"], "log": told[-1]["body"],
                  "record": self.record(pack_id).read_text(encoding="utf-8")})
            return result

        answer: dict[str, Any] | None = None
        with self._monkeypatch.context() as watched:
            watched.setattr(record, "write", writing)
            watched.setattr(switch, "set_frontmatter_field", setting)
            watched.setattr(setter, "plan_log_writes", logging)
            watched.setattr(temporal, "now", lambda: at)  # Python gives each page the time of its own commit
            try:
                answer = {"operation": operations.OPERATION, **getattr(pack_disable, action)(self.root, pack_id)}
            except (Died, PackError, OpError) as error:
                assert isinstance(error, Died) == (dies_after is not None), error
                assert refused or dies_after, error
        if dies_after is None:  # the engine gives every step of a call, so one that stopped compares nothing
            self.calls.append(asked)
            self.expected.append({"refused": refused} if refused else {"steps": steps, "answer": answer})
        return answer

    def compare(self, binary: str, *, decided: int) -> None:  # noqa: F811
        """The engine's answers against Python's, of which this many are no refusal."""
        folder = self._tmp / "calls"
        folder.mkdir()
        (folder / "calls.json").write_text(json.dumps(self.calls), encoding="utf-8")
        subprocess.run(  # noqa: S603
            [binary, "--ignored", "--exact", "packs::proof::decide_the_calls"], check=True, timeout=120,
            env={**os.environ, "EVERMATTER_PACK_CALLS": str(folder)})
        made = json.loads((folder / "made.json").read_text(encoding="utf-8"))
        # Text, since two objects are equal whose fields are in another order.
        for number, (ours, theirs) in enumerate(zip(made, self.expected, strict=True)):
            assert json.dumps(ours, ensure_ascii=False, indent=1) == json.dumps(theirs, ensure_ascii=False, indent=1), number
        assert sum("steps" in answer for answer in made) == decided > 0


@pytest.fixture(params=[kbdir.Layout.NESTED, kbdir.Layout.ROOT], ids=["nested", "root"])
def bench(request, tmp_path, monkeypatch):
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", request.param)
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    root = tmp_path / "vault"
    with library_scope():
        init.init_vault(root)
        monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
        yield Bench(root, tmp_path, monkeypatch)


@pytest.mark.parametrize(("files", "steps"), [(ONE, 3), (THREE, 5), (pack(), 2)], ids=["one", "three", "none"])
def test_a_pack_goes_off_and_on_again(bench, binary, files, steps):  # noqa: F811
    bench.install(files)
    for operation in (OFF, OFF, ON, ON, OFF):
        bench.call(operation)
    assert [len(call["steps"]) for call in bench.expected] == [steps, 2, steps, 2, steps]
    bench.compare(binary, decided=5)


def test_the_skill_and_the_words_of_the_shared_fixture_go_off_and_on(bench, binary):  # noqa: F811
    """Its collections refer to each other, which needs the collection store, so one of them stands for the three."""
    files = files_of("v1")
    files["collections/books.md"] = _COLLECTION
    lines = files["pack.yaml"].decode().splitlines(keepends=True)
    files["pack.yaml"] = "".join(line for line in lines if "sessions.md" not in line and "opinions.md" not in line).encode()
    del files["collections/sessions.md"], files["collections/opinions.md"]
    skill = "skills/reading/SKILL.md"
    files[skill] = files[skill].replace(b"[[@sessions]]", b"[[@books]]").replace(b"[[@opinions]]", b"[[@books]]")
    bench.install(files)
    for operation in (OFF, ON):
        bench.call(operation, pack_id="reading-list")
    bench.compare(binary, decided=2)


@pytest.mark.parametrize(("status", "stays"), [("published", "on"), ("draft", "off"), ("''", "on"), ("[active]", "on")])
def test_a_status_set_by_hand_stays(bench, binary, status, stays):  # noqa: F811
    bench.install(THREE)
    bench.edit("saw", "status: active", f"status: {status}")
    before = bench.status("saw")
    answers = [bench.call(operation) for operation in (OFF, ON)]
    assert bench.status("saw") == before
    assert f"the skill stays {stays}" in answers[0]["outcome"]
    bench.compare(binary, decided=2)


def test_a_page_that_was_edited_since_or_has_the_wanted_status(bench, binary):  # noqa: F811
    bench.install(THREE)
    bench.edit("saw", "1. Look", "0. Sharpen it.\n1. Look")
    bench.edit("saw", "status: active", "status: active\nteeth: [5, 7]\nnote: \"a: b\"")
    bench.edit("plane", "status:\n", f"status: {switch.off_status()}\n")  # by hand, and the wanted one
    bench.edit("adze", "name: adze\n", "")  # a page that is no skill any more
    for operation in (OFF, ON, OFF):
        bench.call(operation)
    bench.compare(binary, decided=3)


def test_a_page_that_is_gone_and_one_that_moved(bench, binary, monkeypatch):  # noqa: F811
    bench.install(THREE)
    bench.skill("adze").unlink()
    with monkeypatch.context() as published:
        published.setattr(memory_refs, "owners_without_walk", lambda *_: ())
        said = bench.call(OFF)
    assert said["diagnostics"]["switch"]["left_alone"][0]["cause"] == "missing_page"
    bench.skill("planer").parent.mkdir()
    bench.skill("plane").rename(bench.skill("planer"))
    bench.call(OFF, "page_unported")
    bench.compare(binary, decided=1)


def test_an_install_that_stopped_is_dropped_and_stays_off(bench, binary):  # noqa: F811
    bench.install(ONE)
    bench.rewrite(lambda entry: setattr(entry, "state", record.INSTALLING))
    assert "The unfinished install was dropped" in bench.call(OFF)["outcome"]
    bench.call(ON, "page_unported")
    bench.call(OFF)
    bench.compare(binary, decided=2)


@pytest.mark.parametrize("pending", ["install", "upgrade", "enable"])
def test_a_switch_that_another_operation_left_is_settled(bench, binary, pending):  # noqa: F811
    bench.install(ONE)
    bench.rewrite(lambda entry: setattr(entry, "switch_pending", pending))
    said = bench.call(OFF)["outcome"]
    assert ("The unfinished switch was settled" in said) == (pending != "enable")
    bench.call(ON)
    bench.compare(binary, decided=2)


def test_a_held_collection_keeps_the_skills_off(bench, binary):  # noqa: F811
    bench.install(ONE)
    hold = {"reason": "revision", "differences": ["mood"], "proposed": {}}
    bench.rewrite(lambda entry: setattr(entry.parts["tools"], "held", hold))
    for operation in (OFF, ON):
        bench.call(operation)
    assert bench.status("plane") == switch.off_status()
    bench.compare(binary, decided=2)


def test_a_skill_that_took_the_name_and_a_kept_archive_that_is_gone(bench, binary):  # noqa: F811
    bench.install(ONE)
    bench.call(OFF)
    other = bench.skill("other")
    other.parent.mkdir()
    other.write_text("---\nname: plane\ndescription: Another plane.\n---\n\nPlane it.\n", encoding="utf-8")
    bench.call(ON, "page_unported")
    other.unlink()
    (bench.root / record.source_rel(PACK, "1.0.0")).unlink()
    bench.call(ON, "page_unported")
    bench.call(OFF)
    bench.call(OFF, "name_unresolved", pack_id="no-such-pack")
    bench.compare(binary, decided=2)


def test_a_mapped_collection_and_a_mapped_skill(bench, binary):  # noqa: F811
    bench.install(THREE)
    bench.rewrite(lambda entry: setattr(entry.parts["adze"], "disposition", record.MAPPED))
    assert "you manage this mapped skill" in bench.call(OFF)["outcome"]
    bench.call(ON)
    bench.rewrite(lambda entry: setattr(entry.parts["tools"], "disposition", record.MAPPED))
    bench.call(OFF)
    bench.call(ON, "page_unported")
    bench.compare(binary, decided=3)


def test_a_record_that_python_would_write_in_another_way_is_left_to_it(bench, binary):  # noqa: F811
    bench.install(ONE)
    text = bench.record().read_text(encoding="utf-8")
    held = json.loads(text)
    held["pack"]["parts"]["plane"]["wood"] = "beech"
    for other in (json.dumps(json.loads(text), indent=1), json.dumps(held, ensure_ascii=False, sort_keys=True) + "\n"):
        bench.record().write_text(other, encoding="utf-8")
        bench.call(OFF, "page_unported")
        bench.record().write_text(text, encoding="utf-8")
        bench.skill("plane").write_text(bench.skill("plane").read_text(encoding="utf-8").replace(switch.off_status(), "active"), encoding="utf-8")
    bench.call(OFF)
    bench.compare(binary, decided=1)


@pytest.mark.parametrize("dies_after", [1, 2, 4], ids=["the first record", "the first of three skills", "the last skill"])
@pytest.mark.parametrize("operation", [OFF, ON])
def test_the_same_call_ends_what_a_process_that_died_began(bench, binary, operation, dies_after):  # noqa: F811
    bench.install(THREE)
    if operation == ON:
        bench.call(OFF)
    bench.call(operation, dies_after=dies_after)
    if operation == OFF:
        bench.call(ON, "page_unported")  # Python says to finish the disable first
    bench.call(operation)
    assert len(bench.expected[-1]["steps"]) == 5 - dies_after
    entry = record.read(bench.root, PACK).installed()
    assert (entry.state, entry.switch_pending) == ((record.DISABLED if operation == OFF else record.INSTALLED), None)
    wanted = [switch.off_status()] * 3 if operation == OFF else ["active", None, None]
    assert [bench.status(name) for name in ("saw", "adze", "plane")] == wanted
    bench.compare(binary, decided=1 if operation == OFF else 2)


@pytest.mark.parametrize("then", [ON, OFF])
def test_a_process_that_died_between_the_record_and_the_page(bench, binary, then, monkeypatch):  # noqa: F811
    """The record names the status that it was about to write, and the hash of the page by which the next call knows it."""
    bench.install(ONE)
    bench.call(OFF)
    write, paths = vault.batch_atomic_write, {bench.record(), bench.skill("plane")}

    def stops(writes: Any, *arguments: Any, **more: Any) -> Any:
        writes = list(writes)
        if paths <= {item.path for item in writes}:
            write([item for item in writes if item.path == bench.record()], vault_root=bench.root)
            raise OpError(BUSY_CODE, "Stopped before the page")
        return write(writes, *arguments, **more)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(vault, "batch_atomic_write", stops)
        with pytest.raises(OpError):
            pack_disable.enable(bench.root, PACK)
    assert record.read(bench.root, PACK).installed().parts["plane"].switch_before_hash
    bench.call(then)
    assert bench.status("plane") == ("active" if then == ON else switch.off_status())
    bench.compare(binary, decided=2)

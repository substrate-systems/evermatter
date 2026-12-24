"""A save that places a file of its own leaves that file and all of its rows, or neither.

As in `test_save_commit.py`, Python plans the save and becomes the engine at its commit. A plan of `planned` has no form
for a file, so this file adds one: run as a script, it is the driver of `tests/second_writer_process.py` whose plans keep
the file that a save of evidence brings, with its text or as a path where the bytes wait. The engine is then killed
before, at and after the placing and after its commit, and the client sends the same call again.

Run it as `test_save_commit.py`: ``PYTHONPATH=tests pytest -p conftest native/test_save_original.py``.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import shutil
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "benchmarks"), str(ROOT / "tests")]

#: What the next save does with its file, in a JSON file beside the vault.
ORDER = "original.json"


def drive() -> None:
    """The role of `second_writer_process.py` that the command line names, with plans that have a file."""
    from write_conformance import planned

    from evermatter import save_audit

    plan, frame = planned.plan, planned.frame

    def with_file(vault: Path, conn: Any, change: Any) -> dict[str, Any]:
        order = json.loads((vault.parent / ORDER).read_text(encoding="utf-8"))
        (record,) = change.binaries
        file = vault / record.rel
        text = file.read_bytes()
        # Python has placed its file already, with a work folder beside it. The engine starts without them.
        file.unlink()
        for work in file.parent.glob(".exomem-batch-*"):
            shutil.rmtree(work)
        for folder in file.parents:
            with suppress(OSError):  # a folder that holds something else stays
                folder.rmdir()
        original = {"kind": "original", "page": record.rel, "vault": str(vault), "stage": str(vault / "_UploadStage"),
                    "sha256": record.sha256, "size": record.size}
        if order["form"] == "text":
            original["text"] = text.decode()
        else:
            staged = vault.parent / "staged.txt"
            staged.write_bytes(text[:-1] + b"?" if order.get("case") == "changed" else text)
            original["staged"] = str(staged)
        if order.get("case") == "taken":
            before = os.umask(0o077)  # as the folders that a save makes
            file.parent.mkdir(parents=True, exist_ok=True)
            os.umask(before)
            file.write_text("mine", encoding="utf-8")
        made = plan(vault, conn, dataclasses.replace(change, binaries=()))
        made["writes"].append(original)
        return made

    def framed(store: Path, conn: Any, *arguments: Any, **options: Any) -> dict[str, Any]:
        made = frame(store, conn, *arguments, **options)
        # Where the service looks for the journal of a core that died.
        journal = store.with_name(save_audit.JOURNAL_DIRNAME)
        journal.mkdir(mode=0o700, exist_ok=True)
        made["grant"]["journal"] = str(journal)
        order = json.loads((Path(made["save"]["writes"][-1]["vault"]).parent / ORDER).read_text(encoding="utf-8"))
        if order.get("case") == "anew":
            made["save"]["anew"] = copy.deepcopy(made["save"])
            page = made["save"]["writes"][-1]["page"]
            made["save"]["writes"][-1]["page"] = page.removesuffix(".txt") + " of an old plan.txt"
        return made

    planned.plan, planned.frame = with_file, framed
    source = ROOT / "tests" / "second_writer_process.py"
    # Its core is a child of the same file, which must be this one.
    role = {"__name__": "__main__", "__file__": __file__}
    exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), role)  # noqa: S102 - the tests' own driver


if __name__ == "__main__":
    drive()
    raise SystemExit

import pytest  # noqa: E402
import test_store_second_writer  # noqa: E402
from hard_kill import KILLED  # noqa: E402
from test_managed_collections_migration import coordinator_url  # noqa: E402, F401
from test_save_commit import engine, held, save_binary  # noqa: E402, F401
from test_store_save_settling import Process, outcome, service, template  # noqa: E402, F401

from evermatter import save_protocol, upload_stage  # noqa: E402

pytestmark = pytest.mark.timeout(600)

TEXT = "Kelp was counted along the breakwater.\r\n\n"
FORMS = pytest.mark.parametrize("form", ["text", "path"])
#: The steps around the placing: before it, with the folders made, with the file under its name.
PLACING = ("pages", "placing", "whole")


@pytest.fixture(autouse=True)
def driver(monkeypatch, template) -> None:  # noqa: F811 - the vault is built by the driver as it is
    monkeypatch.setattr(test_store_second_writer, "DRIVER", Path(__file__))


class Files:
    """The vault of the running service and the files that its saves of evidence place."""

    def __init__(self, running: Process, form: str) -> None:
        self.running, self.form = running, form
        self.vault = Path(running.child.args[-1]) / "vault"

    def call(self, name: str) -> tuple[str, dict[str, Any], str]:
        arguments = {"scope": "Harbor survey", "category": "Field notes", "name": f"{name}.txt", "text": f"{name}. {TEXT}"}
        return "save_evidence", arguments, f"key-{name}"

    def save(self, name: str, step: str, case: str | None = None) -> tuple[str, Any]:
        """Ask a new engine for the save, up to ``step``."""
        (self.vault.parent / ORDER).write_text(json.dumps({"form": self.form, "case": case}), encoding="utf-8")
        token = save_protocol.new_token()
        return token, self.running.ask("core", step, token, {"path": f"{self.path(name)}.md", "mutated": True}, *self.call(name))

    def path(self, name: str) -> str:
        return f"Evidence/Harbor survey/Field notes/{name}.txt"

    def rows(self) -> dict[str, Any]:
        return {**held(self.running), "store_binaries": self.running.ask("rows", "SELECT * FROM store_binaries ORDER BY 1")}

    def named(self, name: str) -> dict[str, bytes]:
        """Every file of the vault that has ``name`` in its own and is no page."""
        found = self.vault.rglob(f"*{name}*")
        return {path.relative_to(self.vault).as_posix(): path.read_bytes() for path in found if path.suffix != ".md"}

    def stands(self, name: str, token: str | None) -> None:
        """The save is there once: its file, the file's rows and its page."""
        text = f"{name}. {TEXT}".encode()
        path, sha256 = self.path(name), hashlib.sha256(text).hexdigest()
        assert self.named(name) == {path: text}
        assert (self.vault / path).stat().st_mode & 0o777 == 0o600
        assert (self.vault / path).parent.stat().st_mode & 0o777 == 0o700
        ask = self.running.ask
        assert ask("rows", "SELECT path, sha256, size FROM store_binaries WHERE path LIKE ?", f"%{name}%") == [[path, sha256, len(text)]]
        assert ask("rows", "SELECT path FROM store_audit WHERE path LIKE ? ORDER BY seq", f"%{name}%") == [[f"{path}.md"], [path]]
        assert ask("rows", "SELECT path FROM store_pages WHERE path LIKE ?", f"%{name}%") == [[f"{path}.md"]]
        assert ask("rows", "SELECT sha256, size, derivation FROM store_canonicity WHERE path = ?", path) == [[sha256, len(text), "original"]]
        assert ask("rows", "SELECT path, name_key FROM store_path_keys WHERE path = ?", path) == [[path, None]]
        for queue in ("store_projection_queue", "store_derivation_queue"):
            assert ask("rows", f"SELECT path FROM {queue} WHERE path = ?", path) == []  # noqa: S608
        if token is not None:
            assert outcome(self.running, token) == ["saved"]

    def retried(self, name: str, token: str) -> None:
        """The client's same call again, twice, is answered as saved and saves once."""
        for _again in range(2):
            reply = self.running.ask("call", *self.call(name))
            assert self.path(name) in json.dumps(reply), reply
        self.stands(name, token)


@FORMS
def test_a_core_that_dies_around_the_placing_leaves_no_row_and_the_retry_has_the_same_name(service, form):  # noqa: F811
    """Catches a file that no row names, which would give the retry another name, and rows of a file that is not there."""
    running, _restarted = service
    files = Files(running, form)
    for step in PLACING:
        name = f"Kelp {step}"
        assert running.ask("settle")
        before = files.rows()
        token, said = files.save(name, step)
        assert said == {"died": KILLED}, step
        assert files.rows() == before, step
        placed = {files.path(name): f"{name}. {TEXT}".encode()} if step == "whole" else {}
        assert files.named(name) == placed, step
        files.retried(name, token)
    # What a dead core staged is nobody's, and the next start of the service removes it.
    stage = files.vault / "_UploadStage"
    assert len(list(stage.iterdir())) == 5, "a lock for each of the three saves, and a part for the two that placed nothing"
    upload_stage._sweep(upload_stage._open_directory(stage))
    assert list(stage.iterdir()) == []


@FORMS
def test_a_committed_file_stays_and_is_not_saved_again(service, form):  # noqa: F811
    """Catches a file that a settled token takes away from a save that stands."""
    running, _restarted = service
    files = Files(running, form)
    for step in ("committed", "advanced", "none"):
        name = f"Kelp {step}"
        token, said = files.save(name, step)
        assert "revision" in said if step == "none" else said == {"died": KILLED}
        files.stands(name, token)
        ((kept,),) = running.ask("rows", "SELECT value FROM store_meta WHERE key = ?", f"core.result.{token}")
        (pages,) = json.loads(kept)["intents"]
        assert f"{files.path(name)}.md" in pages["wrote"] and files.path(name) not in pages["wrote"]
        files.retried(name, token)


@FORMS
def test_a_name_that_is_taken_is_left_and_nothing_is_saved(service, form):  # noqa: F811
    """Catches a save that writes over a person's file, or takes it away when it gives up."""
    running, _restarted = service
    files = Files(running, form)
    assert running.ask("settle")
    before = files.rows()
    token, said = files.save("Kelp tally", "none", "taken")
    assert said == {"refused": "conflict"}
    assert (files.rows(), outcome(running, token)) == (before, [])
    assert files.named("Kelp tally") == {files.path("Kelp tally"): b"mine"}
    (files.vault / files.path("Kelp tally")).unlink()
    files.retried("Kelp tally", token)


def test_a_file_that_changed_while_it_was_staged_is_refused(service):  # noqa: F811
    """Catches a hash in the store that the file does not have."""
    running, _restarted = service
    files = Files(running, "path")
    assert running.ask("settle")
    before = files.rows()
    token, said = files.save("Kelp tally", "none", "changed")
    assert said == {"refused": "conflict"}
    assert (files.rows(), files.named("Kelp tally")) == (before, {})
    assert (files.vault.parent / "staged.txt").read_bytes().endswith(b"?"), "the staged file is not the core's to remove"
    files.retried("Kelp tally", token)


@FORMS
def test_a_plan_that_is_made_anew_places_its_own_file(service, form):  # noqa: F811
    """Catches the file of the first plan, whose name may be taken since, and one that nobody removes after a crash."""
    running, _restarted = service
    files = Files(running, form)
    for step in ("placing", "whole", "none"):
        name = f"Kelp {step}"
        token, said = files.save(name, step, "anew")
        if step == "none":
            assert "revision" in said, said
            files.stands(name, token)
        else:
            assert said == {"died": KILLED}
            assert list(files.named(name)) == ([files.path(name)] if step == "whole" else [])
        files.retried(name, token)


def test_a_file_that_is_not_the_cores_stays_when_its_token_is_cancelled(service):  # noqa: F811
    """Catches a person's file that goes because a dead core had been about to give its own that name."""
    running, _restarted = service
    files = Files(running, "text")
    token, said = files.save("Kelp tally", "whole")
    assert said == {"died": KILLED}
    (files.vault / files.path("Kelp tally")).write_text("mine", encoding="utf-8")
    running.ask("call", *files.call("Kelp tally"))
    assert outcome(running, token) in (["saved"], ["cancelled"])
    assert files.named("Kelp tally")[files.path("Kelp tally")] == b"mine"


def test_the_audit_judges_the_file_of_a_save(service):  # noqa: F811
    """Catches an audit that stops at a journal with a file, and one that takes the file for a page that is gone."""
    from evermatter import save_audit, save_audit_child, save_audit_saves
    from evermatter.collection_store import connection

    running, _restarted = service
    files = Files(running, "text")
    token, said = files.save("Kelp tally", "none")
    assert "revision" in said
    (store,) = (files.vault.parent / "state").rglob(connection.STORE_FILENAME)
    order = save_audit.Order(
        vault=str(files.vault), store=str(store), journals=str(store.with_name(save_audit.JOURNAL_DIRNAME)),
        since_ms=0, until_ms=1 << 62, base_seq=0, base_head=None, pages=1, own_pages=0, seconds=60.0)
    with connection.staging_store(store) as conn:
        read = save_audit_saves.read(conn, order)
        [save] = read.window
        assert not read.unread
        assert list(save.originals) == [files.path("Kelp tally")]
        found = {line["page"]: line for line in save_audit_child._text(conn, save, said["revision"], {}, {})}
        assert found[files.path("Kelp tally")] == {"page": files.path("Kelp tally"), "classes": []}
        wrong = dataclasses.replace(save, originals={files.path("Kelp tally"): "0" * 64})
        found = {line["page"]: line for line in save_audit_child._text(conn, wrong, said["revision"], {}, {})}
        assert found[files.path("Kelp tally")]["classes"] == [save_audit_child.stored_rows.UNPROVED]


def test_the_driver_is_the_one_of_the_other_tests():
    """Catches a rename that would leave these saves without their file."""
    assert os.access(ROOT / "tests" / "second_writer_process.py", os.R_OK)

"""A save that places a file of its own leaves that file and all of its rows, or neither.

As in `test_save_commit.py`, Python plans the save and becomes the engine at its commit. A plan of `planned` has no form
for a file, so this file adds one: run as a script, it is the driver of `tests/second_writer_process.py` whose plans keep
the file that a save of evidence brings, with its text or as a path where the bytes wait. The service gives the file its
name when the engine asks for it (`evermatter.save_place`). The engine is killed before it asks, after the answer and
after its commit, or hears the answer too late, and the client sends the same call again.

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
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "benchmarks"), str(ROOT / "tests")]

#: What the next save does with its file, in a JSON file beside the vault.
ORDER = "original.json"
#: What somebody else leaves of a file between its name and the commit.
TOUCHED = {"edited": b"mine now", "replaced": b"mine", "removed": None}


def drive() -> None:
    """The role of `second_writer_process.py` that the command line names, with plans that have a file."""
    from write_conformance import planned

    from evermatter import save_audit, save_place

    plan, frame, place = planned.plan, planned.frame, save_place.place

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
        original = {"kind": "original", "page": record.rel, "stage": str(vault / "_UploadStage"),
                    "sha256": record.sha256, "size": record.size}
        if order["form"] == "text":
            original["text"] = text.decode()
        else:
            staged = vault.parent / "staged.txt"
            staged.write_bytes(text[:-1] + b"?" if order.get("case") == "changed" else text)
            original["staged"] = str(staged)
        if order.get("case") in ("taken", "second"):
            before = os.umask(0o077)  # as the folders that a save makes
            file.parent.mkdir(parents=True, exist_ok=True)
            os.umask(before)
            file.write_text("mine", encoding="utf-8")
        made = plan(vault, conn, dataclasses.replace(change, binaries=()))
        if order.get("case") == "second":  # another file of the same save comes first, and its name is free
            made["writes"].append({**original, "page": record.rel.removesuffix(".txt") + " of the pair.txt"})
        made["writes"].append(original)
        return made

    def placed(root: Path, made: list[Any], moves: Any, until: float) -> Any:
        said = place(root, made, moves, until)
        case = json.loads((root.parent / ORDER).read_text(encoding="utf-8")).get("case")
        if case == "late":
            time.sleep(max(until - time.monotonic(), 0) + 0.05)
        elif case in TOUCHED:  # by somebody else, before the engine hears that the file has its name
            file, other = root / moves[-1]["to"], root.parent / "theirs.txt"
            other.write_bytes(TOUCHED[case] or b"")
            if case == "edited":
                file.write_bytes(other.read_bytes())
            elif case == "replaced":
                other.replace(file)
            else:
                file.unlink()
        return said

    def framed(store: Path, conn: Any, *arguments: Any, **options: Any) -> dict[str, Any]:
        made = frame(store, conn, *arguments, **options)
        # Where the service looks for the journal of a core that died.
        journal = store.with_name(save_audit.JOURNAL_DIRNAME)
        journal.mkdir(mode=0o700, exist_ok=True)
        made["grant"]["journal"] = str(journal)
        order = json.loads((Path(made["save"]["writes"][-1]["stage"]).parent.parent / ORDER).read_text(encoding="utf-8"))
        if order.get("case") == "anew":
            made["save"]["anew"] = copy.deepcopy(made["save"])
            page = made["save"]["writes"][-1]["page"]
            made["save"]["writes"][-1]["page"] = page.removesuffix(".txt") + " of an old plan.txt"
        return made

    planned.plan, planned.frame, save_place.place = with_file, framed, placed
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

from evermatter import save_protocol, save_settle, upload_stage  # noqa: E402

pytestmark = pytest.mark.timeout(600)

TEXT = "Kelp was counted along the breakwater.\r\n\n"
FORMS = pytest.mark.parametrize("form", ["text", "path"])
#: The steps around the placing: before it, right before the question, and with the file under its name.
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

    def save(self, name: str, step: str, case: str | None = None, *, token: str | None = None) -> tuple[str, Any]:
        """Ask a new engine for the save, up to ``step``."""
        (self.vault.parent / ORDER).write_text(json.dumps({"form": self.form, "case": case}), encoding="utf-8")
        token = token or save_protocol.new_token()
        return token, self.running.ask("core", step, token, {"path": f"{self.path(name)}.md", "mutated": True}, *self.call(name))

    def path(self, name: str) -> str:
        return f"Evidence/Harbor survey/Field notes/{name}.txt"

    def rows(self) -> dict[str, Any]:
        return {**held(self.running), "store_binaries": self.running.ask("rows", "SELECT * FROM store_binaries ORDER BY 1")}

    def named(self, name: str) -> dict[str, bytes]:
        """Every file of the vault that has ``name`` in its own and is no page."""
        found = self.vault.rglob(f"*{name}*")
        return {path.relative_to(self.vault).as_posix(): path.read_bytes() for path in found if path.suffix != ".md"}

    def stands(self, name: str, token: str, *, by_core: bool = True) -> None:
        """The save is there once: its file, the file's rows and its page. ``token`` says `saved` only when the engine made
        it: a save of Python after the engine has a token of its own."""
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
        assert outcome(self.running, token) == ["saved" if by_core else "cancelled"]

    def retried(self, name: str, token: str, *, by_core: bool = False) -> None:
        """The client's same call again, twice, is answered as saved and saves once."""
        for _again in range(2):
            reply = self.running.ask("call", *self.call(name))
            assert self.path(name) in json.dumps(reply), reply
        self.stands(name, token, by_core=by_core)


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
        assert pages["governed"] is None, "Python hands no page of evidence to its due state"
        files.retried(name, token, by_core=True)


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


@FORMS
@pytest.mark.parametrize("case", ["late", "second", "overrun"])
def test_a_file_that_was_placed_for_no_commit_goes_when_the_token_is_settled(service, form, case):  # noqa: F811
    """Catches a file that no row names, after an answer that the engine heard too late, after an answer that only the
    first of two files has its name, and after a turn that ran out of time once every file was placed. The engine must not call such a save refused, because then nobody takes it back."""
    running, _restarted = service
    files = Files(running, form)
    assert running.ask("settle")
    before = files.rows()
    name = "Kelp tally"
    token, said = files.save(name, "overrun" if case == "overrun" else "none", case)
    assert said == {"refused": "files_unsettled"}
    assert (files.rows(), outcome(running, token)) == (before, [])
    text, path = f"{name}. {TEXT}".encode(), files.path(name)
    if case != "second":
        assert files.named(name) == {path: text}
    else:
        assert files.named(name) == {path: b"mine", path.replace("tally", "tally of the pair"): text}
        (files.vault / path).unlink()
    files.retried(name, token)


@pytest.mark.parametrize("case", list(TOUCHED))
def test_a_file_that_changes_between_its_name_and_the_commit_is_not_saved(service, case):  # noqa: F811
    """The store states only the hash of a file that is there, and the person's change stays."""
    running, _restarted = service
    files = Files(running, "text")
    assert running.ask("settle")
    before, name = files.rows(), "Kelp tally"
    token, said = files.save(name, "none", case)
    assert said == {"refused": "files_unsettled"}
    assert (files.rows(), outcome(running, token)) == (before, [])
    if TOUCHED[case] is None:
        files.retried(name, token)
        return
    assert files.named(name) == {files.path(name): TOUCHED[case]}
    running.ask("call", *files.call(name))
    assert outcome(running, token) == ["cancelled"]
    assert (files.vault / files.path(name)).read_bytes() == TOUCHED[case]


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
        files.retried(name, token, by_core=step == "none")


def test_an_old_uncommitted_placement_is_cancelled_before_the_retry(service):  # noqa: F811
    running, _restarted = service
    files = Files(running, "text")
    fresh = save_protocol.new_token()
    old_ms = int((save_settle.asked_at(fresh) - 6 * 86_400 - 1) * 1000)
    token = f"{old_ms:012x}{fresh[12:]}"
    name = "Outer buoy"
    assert files.save(name, "whole", token=token) == (token, {"died": KILLED})
    assert files.named(name) == {files.path(name): f"{name}. {TEXT}".encode()}
    assert outcome(running, token) == []
    reply = running.ask("call", *files.call(name))
    assert files.path(name) in json.dumps(reply), reply
    files.stands(name, token, by_core=False)


@pytest.mark.parametrize("theirs", ["other bytes", "the same bytes"])
def test_a_file_that_is_not_the_cores_stays_when_its_token_is_cancelled(service, theirs):  # noqa: F811
    """Catches a person's file that goes because a save that did not commit had the same name for its own."""
    running, _restarted = service
    files = Files(running, "text")
    token, said = files.save("Kelp tally", "whole")
    assert said == {"died": KILLED}
    file, other = files.vault / files.path("Kelp tally"), files.vault.parent / "theirs.txt"
    other.write_bytes(b"mine" if theirs == "other bytes" else file.read_bytes())
    number = other.stat().st_ino
    other.replace(file)
    running.ask("call", *files.call("Kelp tally"))
    assert outcome(running, token) in (["saved"], ["cancelled"])
    assert file.stat().st_ino == number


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

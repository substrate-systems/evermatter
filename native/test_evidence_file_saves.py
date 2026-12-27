"""The engine keeps an uploaded file as an original with its page beside it, as Python does: the same rows, bytes and answer.

Three parts: each case of `write_conformance.cases_evidence_files` with the reason of each save that Python keeps, what
the door holds before the core is asked and lets go after it, and random saves on the twins of `test_hunt_S3.py`.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_evidence_file_saves.py``.
"""

from __future__ import annotations

import base64
import io
import json
import os
import random
import sys
import time
import unicodedata
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack
from functools import partial
from pathlib import Path
from typing import Any

import test_hunt_S3 as hunt  # its folder is on the path, or is that of this script

#: A step of this file: another mode for a folder, which it needs back before the run ends.
MODE = "a folder's mode"
#: A step of this file: the service places files in time, and the engine hears of it too late, until the step says so.
LATE = "a late answer"


# --- the child: one twin ----------------------------------------------------------------------


def child(argv: list[str]) -> int:
    """`test_hunt_S3.child`, where a step names an upload by what it holds, and `MODE` and `LATE` are steps too."""
    from read_conformance.serve import Outcome
    from write_conformance import candidate, cases_evidence_files

    from evermatter import client_artifacts

    product = candidate.Python.call

    async def call(self: Any, at: Any, step: Any, arguments: Mapping[str, Any]) -> Any:
        if step.tool == MODE:
            (Path(os.environ["EVERMATTER_VAULT_PATH"]) / arguments["path"]).chmod(arguments["mode"])
            return Outcome(False, {})
        if step.tool == LATE:
            _answer_late(ends=arguments["ends"])
            return Outcome(False, {})
        if step.tool in ("save_evidence", "save_source") and "held" in arguments:
            held = arguments["held"]
            cases_evidence_files._worker(held["worker"])
            file = cases_evidence_files._held(
                held["name"], bytes.fromhex(held["hex"]), held["mark"], held["type"], lane=step.tool.removeprefix("save_"))
            source = arguments.get("source")
            arguments = {**{name: value for name, value in arguments.items() if name not in ("held", "source")}, "files": [file]}
            if source is not None:  # what the Source of this file says of itself at the commit, as `link_comments` reads it
                with client_artifacts.evidence_source_access(lambda: (source["protected"], source["classes"])):
                    return await product(self, at, step, arguments)
        return await product(self, at, step, arguments)

    candidate.Python.call = call
    return hunt.child(argv)


def _answer_late(*, ends: bool) -> None:
    from evermatter import save_place

    if ends:
        save_place.place = save_place.place.args[0]  # type: ignore[attr-defined]
        return

    def placed(place: Any, root: Path, made: list[Any], moves: Any, until: float) -> Any:
        said = place(root, made, moves, until)
        time.sleep(max(until - time.monotonic(), 0) + 0.1)
        return said

    save_place.place = partial(placed, save_place.place)


if __name__ == "__main__":
    raise SystemExit(child(sys.argv[1:]))

import pytest  # noqa: E402
from write_conformance import cases, cli, served  # noqa: E402
from write_conformance.sources import START  # noqa: E402

from evermatter import (  # noqa: E402
    client_artifacts,
    commands,
    held_uploads,
    media_processing,
    save_route,
    save_state_evidence,
    save_state_files,
    source_taxonomy,
    write_intake_inputs,
    write_intake_pins,
)
from evermatter.cli_ops import OpError  # noqa: E402
from evermatter.governance import raw_protection  # noqa: E402

pytestmark = pytest.mark.timeout(900)
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")

#: Why the engine hands a save of each case to Python, and nothing for a case that is the engine's whole.
KEPT_BY_PYTHON = {
    "save_evidence_file/rows": set(),
    "save_evidence_file/shown": set(),
    "save_evidence_file/text": {"args_unported"},
    "save_evidence_file/odd_bytes": set(),
    "save_evidence_file/names": {"args_unported", "case_twin"},
    "save_evidence_file/after_a_source": set(),
    "save_evidence_file/given_back": {"args_unported", "case_twin", "page_unported"},
    "save_evidence_file/given_back_for_its_kind": {"args_unported"},
    "save_evidence_file/given_back_for_its_words": {"args_unported"},
    "save_evidence_file/settled": {"args_unported", "derivation_behind", "registry_skew"},
    "save_evidence_file/doubled_key": {"args_unported", "page_unported"},
}


def test_every_case_is_named_here() -> None:
    assert {case.id for case in cases.CASES if case.command == "save_evidence_file"} == set(KEPT_BY_PYTHON)


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("case", KEPT_BY_PYTHON)
def test_a_kept_file_is_stored_and_answered_as_python_does(
    case: str, layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """A row, a byte or a field of the answer that the engine gets wrong, a call that it hands back for a new reason, and
    an upload that is let go twice or never (`settled`)."""
    code = cli.main(["--candidate", "served", "--case", case, "--layout", layout, "--out", str(tmp_path / "out")])
    board = json.loads((tmp_path / "out" / "conformance.json").read_text(encoding="utf-8"))
    assert (code, board["different"], board["broken"]) == (0, 0, []), "\n".join(capsys.readouterr())
    made = board["layouts"][layout]["commits"]
    assert made.pop("core") > 0
    assert {name.removeprefix("Python: save_evidence ") for name in made} == KEPT_BY_PYTHON[case]
    for audit in board["audits"].values():
        assert (audit["state"], audit["saves_unread"]) == ("checked_pages_equal", {}), audit


# --- what the hook holds ----------------------------------------------------------------------


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder for held uploads, whose caller is known."""
    monkeypatch.setattr(held_uploads, "_bindings", lambda: ("an invented caller",))
    vault = tmp_path / "vault"
    vault.mkdir()
    return vault


@pytest.fixture
def let_go(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[bool]]:
    """Whether the file was kept, for each time that an upload was let go."""
    kept, release = [], client_artifacts._release_one

    def released(root: Path, artifact: Any, receipt: Any) -> None:
        kept.append(receipt is not None)
        release(root, artifact, receipt)

    monkeypatch.setattr(client_artifacts, "_release_one", released)
    yield kept


def _upload(root: Path, name: str = "winch-list.csv", content: bytes = b"winch\n4\n", *, lane: str = "evidence",
            content_type: str | None = "text/csv") -> dict[str, Any]:
    secret = base64.urlsafe_b64encode(name.encode().ljust(32, b"-")[:32]).decode().rstrip("=")
    return held_uploads.hold(root, io.BytesIO(content), lane=lane, filename=name, content_type=content_type,
                             max_bytes=64 << 20, secret=secret)["file"]


def _call(*files: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"scope": "Harbor watch", "category": "Winches", "files": [*files], **more}


def _is_held(root: Path, file: dict[str, Any]) -> bool:
    return held_uploads.live(root, file["download_url"]) is not None


def _hold(root: Path, call: dict[str, Any]) -> AbstractContextManager[Any]:
    return save_state_files.hold_evidence(None, root, call)  # type: ignore[arg-type]


def test_the_state_names_the_file_where_it_waits(root: Path, let_go: list[bool]) -> None:
    file = _upload(root)
    with _hold(root, _call(file)) as filed:
        assert Path(filed.state["path"]).read_bytes() == b"winch\n4\n"
        said = {name: value for name, value in filed.state.items() if name not in ("path", "sha256", "kind", "inspected")}
        assert said == {"size": 8, "content_type": "text/csv", "file_id": file["file_id"], "name": "winch-list.csv", "media": None}
        assert (filed.state["inspected"]["format"], filed.state["inspected"]["rows"]) == ("csv", 1)
        assert not _is_held(root, file)
    assert (let_go, _is_held(root, file)) == ([False], True), "a save that nobody made keeps the upload"


@pytest.mark.parametrize("name", [
    "winch.html", "winch.srt", "winch.eml", "winch.ics", "winch.pdf", "winch.png", "winch.mp3", "winch.docx", "winch.asice", "winch",
])
def test_a_file_that_the_core_does_not_port_is_held_and_not_stated(root: Path, let_go: list[bool], name: str) -> None:
    file = _upload(root, name)
    with _hold(root, _call(file)) as filed:
        assert filed.state is None
        assert write_intake_inputs.current_source_attempt(root) is not None, "Python would claim the upload again"
    assert (let_go, _is_held(root, file)) == ([False], True)


def test_a_file_that_a_worker_reads_is_stated_where_there_is_one(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a worker Python writes the page twice and derives its rows once, and after the core they would be derived twice."""
    monkeypatch.setattr(media_processing, "_RUNTIME_UNAVAILABLE", {})
    file = _upload(root, "winch-talk.txt", content_type="text/plain")
    with _hold(root, _call(file)) as filed:
        assert filed.state is not None
        assert filed.state["media"] == "text"
    media_processing.set_media_runtime_unavailable(root, reason="none", next_action="none")
    with _hold(root, _call(file)) as filed:
        assert filed.state is None
    with _hold(root, _call(_upload(root))) as filed:
        assert filed.state is not None, "no worker reads this one anyway"


def test_a_kind_with_a_class_is_no_plain_one(root: Path) -> None:
    """The core gives the page of a file no class. The registries say of its kind whether it needs one, not the held file:
    that is stated first, and a class that someone gives the kind in between would be lost."""
    with _hold(root, _call(_upload(root))) as filed:
        kind = filed.state["kind"]
    assert kind in save_state_evidence.state(root)["plain_kinds"]
    overlay = source_taxonomy.registry_path(root)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(f"schema_version: 1\nsource_kinds:\n  {kind}:\n    sensitivity: [health]\n", "utf-8")
    assert kind not in save_state_evidence.state(root)["plain_kinds"]


def test_a_file_above_the_bound_is_not_stated(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(save_state_files, "MAX_BYTES", 7)
    with _hold(root, _call(_upload(root))) as filed:
        assert filed.state is None


def test_a_state_that_cannot_be_read_leaves_the_save_to_python(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_arguments: Any, **_options: Any) -> None:
        raise RuntimeError("an invented fault")

    monkeypatch.setattr(save_state_files.source_inspection, "inspect_source", broken)
    with _hold(root, _call(_upload(root))) as filed:
        assert filed.state is None


@pytest.mark.parametrize("more", [
    {"files": 2}, {"files": 0}, {"scope": " "}, {"category": None}, {"text": "Nine"}, {"name": "winch.csv"}, {"upload": {}},
    {"sensitivity": ["health"]}, {"options": {"adoption": {}}}, {"options": {"archive": "members"}},
    {"options": {"transcriptions": []}}, {"options": {"raw_protection": False}},
], ids=str)
def test_any_other_call_is_left_as_it_is(root: Path, more: dict[str, Any]) -> None:
    files = [_upload(root), _upload(root, "winch-plan.csv")]
    call = _call(files[0], **more)
    if more.get("files") == 2:
        call["files"] = files
    elif more.get("files") == 0:
        call["files"] = [{"download_url": "https://winches.invalid/list.csv", "file_id": "winch"}]
    with _hold(root, call) as filed:
        assert (filed.state, write_intake_inputs.current_source_attempt(root)) == (None, None)
        assert all(_is_held(root, file) for file in files)


def test_the_copies_of_a_queued_save_are_left_as_they_are(root: Path) -> None:
    queued = {"version": 1}
    with write_intake_inputs.source_attempt(root, queued), _hold(root, _call(_upload(root))) as filed:
        assert (filed.state, write_intake_inputs.current_source_attempt(root)) == (None, queued)


@pytest.mark.parametrize("is_claimed", [False, True])
def test_a_file_that_takes_the_protection_of_its_source_is_not_stated(root: Path, is_claimed: bool) -> None:
    """The core would file the comments of a protected video for everyone. The Source is read at the commit, not here."""
    def early() -> tuple[bool, list[str]]:
        raise AssertionError("the Source was read before the commit")

    call = _call(_upload(root))
    with ExitStack() as stack:
        if is_claimed:
            borrowed = stack.enter_context(write_intake_inputs.borrow_source(root, call["files"], lane="evidence"))
            stack.enter_context(write_intake_inputs.source_attempt(root, borrowed))
        with _hold(root, call) as filed:
            assert filed.state is not None
        with client_artifacts.evidence_source_access(early), _hold(root, call) as filed:
            assert filed.state is None


def test_an_upload_for_another_command_stays_where_it_is(root: Path) -> None:
    file = _upload(root, lane="source")
    with _hold(root, _call(file)) as filed:
        assert filed.state is None
    assert _is_held(root, file)


STEPS = ["_schedule_media", "_name_tables", "_release_one", "_note_committed_artifact_targets", "_carrying_batch_advisories"]


@pytest.mark.parametrize("fails", [None, *STEPS])
def test_a_save_of_the_core_spends_the_upload_once_and_never_raises(
    root: Path, let_go: list[bool], monkeypatch: pytest.MonkeyPatch, fails: str | None,
) -> None:
    """The file is in the vault. A caller that hears of a failure here would send it again."""
    said: list[str] = []

    def step(name: str, does: Any) -> None:
        def run(*arguments: Any, **options: Any) -> Any:
            said.append(name)
            if name == fails:
                raise RuntimeError("an invented fault")
            return does(*arguments, **options)

        monkeypatch.setattr(client_artifacts if hasattr(client_artifacts, name) else commands, name, run)

    step("_schedule_media", lambda _manager, _root, path, warnings, *, kept, operation: warnings.extend((path, kept, operation)))
    step("_name_tables", lambda _root, row, artifact: row.update(tables=artifact.filename))
    step("_release_one", client_artifacts._release_one)
    step("_note_committed_artifact_targets", lambda _leaf: None)
    step("_carrying_batch_advisories", lambda _root, leaf: {**leaf, "advice": 1})
    file = _upload(root)
    path = "Evidence/Harbor watch/Winches/winch-list.csv"
    row = {"file_id": file["file_id"], "outcome": "stored", "stored_path": path, "path": path, "warnings": ["No cite"]}
    leaf = {"files": [row], "summary": {"stored": 1, "already_stored": 0, "failed": 0}}
    terminal = {"warnings_count": 1, "leaf_result": leaf}
    with _hold(root, _call(file)) as filed:
        filed.follow(terminal)
    assert said == STEPS, "a step that fails stops no other, and none comes twice"
    media = [] if fails == "_schedule_media" else [path, "evidence", "preserve_artifacts_media"]
    assert row["warnings"] == [*media, "No cite"], "Python words them in this order"
    assert terminal["warnings_count"] == len(row["warnings"])
    assert row.get("tables") == (None if fails == "_name_tables" else "winch-list.csv")
    assert terminal["leaf_result"] == (leaf if fails == "_carrying_batch_advisories" else {**leaf, "advice": 1})
    assert let_go == ([] if fails == "_release_one" else [True])
    assert not _is_held(root, file)


def test_what_python_let_go_is_not_let_go_again(root: Path, let_go: list[bool]) -> None:
    file = _upload(root)
    with _hold(root, _call(file)):
        borrowed = write_intake_inputs.current_source_attempt(root)
        assert isinstance(borrowed, write_intake_inputs.BorrowedSource)
        client_artifacts._release_staged(root, borrowed.files, [None])
    assert (let_go, _is_held(root, file)) == ([False], True)


def test_what_waits_for_the_end_of_the_call_is_not_let_go(root: Path, let_go: list[bool], monkeypatch: pytest.MonkeyPatch) -> None:
    file = _upload(root)
    with _hold(root, _call(file)):
        artifact = write_intake_inputs.current_source_attempt(root).files[0]
        waiting = write_intake_pins.Waiting(
            artifact.reference, artifact.path, artifact.size, artifact.sha256, artifact.content_type, artifact.filename,
            lambda: None, None, None)
        monkeypatch.setattr(write_intake_pins, "waiting", lambda: (waiting,))
    assert (let_go, _is_held(root, file)) == ([], False)


def test_the_files_that_wait_are_bounded_and_refuse_no_other_borrower(root: Path) -> None:
    """Originals and Sources share one bound. A third file goes to Python, which has none."""
    files = [_upload(root, f"winch-{number}.csv") for number in range(4)]
    def held(file: dict[str, Any]) -> AbstractContextManager[Any]:  # as `_hold` borrows, without the attempt that it sets
        return write_intake_inputs.borrow_source(root, [file], slots=save_state_files._SLOTS, lane="evidence")

    with held(files[0]), held(files[1]):
        with write_intake_inputs.borrow_source(root, [files[2]], lane="evidence") as borrowed:
            assert borrowed.refusals == [None]
        with _hold(root, _call(files[3])) as third:
            assert (third.state, _is_held(root, files[3])) == (None, True)
    with _hold(root, _call(files[3])) as again:
        assert again.state is not None


@pytest.mark.parametrize("error", [OpError("COMMIT_UNKNOWN", "an invented end", "Send it again."), KeyboardInterrupt()], ids=["unknown", "killed"])
def test_a_save_whose_end_is_unknown_leaves_the_upload_for_a_retry(root: Path, let_go: list[bool], error: BaseException) -> None:
    """The vault may hold the file by then. The retry finds it by its bytes, and an upload that is gone would not let it ask."""
    file = _upload(root)
    with pytest.raises(type(error)), _hold(root, _call(file)) as filed:
        assert filed.state is not None
        raise error
    assert (let_go, _is_held(root, file)) == ([False], True)


def test_the_hook_is_the_one_of_the_route() -> None:
    assert save_route._CARRIED["preserve_artifacts"] == ("save_evidence",)
    with save_route._FILED["save_evidence"](None, Path("vault"), {"files": []}) as filed:  # type: ignore[arg-type]
        assert filed.state is None


# --- the hunt ---------------------------------------------------------------------------------

vault, layout, twins = hunt.vault, hunt.layout, hunt.twins
bytes_that_are_no_pickle = hunt.bytes_that_are_no_pickle  # used by each test: one random secret in 256 needs it


@pytest.fixture(autouse=True)
def own_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """The twins run this file, whose steps can name an upload."""
    monkeypatch.setattr(hunt, "__file__", __file__)


def _save(name: str, content: bytes, mark: str = "", *, content_type: str | None = "text/csv", worker: bool = True, **more: Any) -> dict[str, Any]:
    held = {"name": name, "hex": content.hex(), "mark": mark, "type": content_type, "worker": worker}
    return {"tool": "save_evidence", "arguments": {"scope": "Harbor watch", "category": "Lamp logs", "held": held, **more}}


TREE = {"tool": hunt.TREE, "arguments": {}}


@needs_engine
def test_the_comments_of_a_protected_source_are_protected_as_python_does(twins: Any) -> None:
    found = twins("root", [_save("winch talk.json", b'{"winch": 4, "anchor": 9}', content_type="application/json",
                                 source={"protected": True, "classes": ["health"]}), TREE])
    assert found.differences() == []
    assert (found.made, found.refused) == (0, {"args_unported": 1})
    [row] = found.engine["steps"][0]["reply"]["files"]
    assert raw_protection.marked(row["stored_path"]), row


READONLY = {
    "evidence original": ("save_evidence", "Evidence/Harbor watch/Lamp logs/winch.csv"),
    "evidence page": ("save_evidence", "Evidence/Harbor watch/Lamp logs/winch.csv.md"),
    "source original": ("save_source", f"Sources/App notes/{START.date()}-pier-parts.csv"),
    "source page": ("save_source", f"Sources/App notes/{START.date()}-pier-parts.csv.md"),
    # The page of a Source without a file. Python asks about it before it knows of the file.
    "source text": ("save_source", f"Sources/App notes/{START.date()}-pier-parts.md"),
}


@needs_engine
@pytest.mark.parametrize("named", READONLY)
def test_one_file_that_a_rule_makes_readonly_is_refused_as_python_does(twins: Any, named: str) -> None:
    """The rule names one path, never its folder. Without it the engine keeps the file."""
    command, path = READONLY[named]

    def save(title: str, name: str, content: bytes) -> dict[str, Any]:
        step = _save(name, content)
        if command == "save_source":
            step = {"tool": command, "arguments": {"title": title, "source_kind": "app-note", "held": step["arguments"]["held"]}}
        return step

    found = twins("root", [
        save("Pier ropes", "rope.csv", b"rope\n7\n"),
        {"tool": hunt.DISK, "arguments": {"path": "_access.yaml", "text": f"readonly: ['{path}']\n"}},
        save("Pier parts", "winch.csv", b"winch\n4\n"), save("Pier lamps", "anchor.csv", b"anchor\n9\n"), TREE])
    assert found.differences() == []
    assert [step.python_made for step in found.run.steps if step.tool == command] == [None, "governance", "governance"]
    before, refused, after = (str(found.engine["steps"][at]["reply"]) for at in (0, 2, 3))
    assert "READONLY_PROTECTED" in refused or "WRITE_REFUSED" in refused, refused
    assert "'stored': 1" in before
    assert "'stored': 1" in after


@needs_engine
def test_an_original_that_was_corrected_or_removed_is_saved_again_as_python_does(twins: Any) -> None:
    """A save that is lost, or taken for a page that is gone, after its correction was removed or its header has a key twice."""
    tree = "Evidence/Harbor watch/Lamp logs/"

    def page(name: str, old: str | None, new: str = "") -> dict[str, Any]:
        return {"tool": hunt.PAGE, "arguments": {"page": f"{tree}{name}.md", "old": old, "new": new}}

    corrected = "ingested_into: []\nstatus: superseded\nsuperseded_by: \"[[new count.csv]]\"\n"
    found = twins("root", [
        _save("old count.csv", b"wicks\n9\n"), _save("new count.csv", b"wicks\n10\n"),
        page("old count.csv", "ingested_into: []\n", corrected), page("new count.csv", None),
        _save("third count.csv", b"wicks\n10\n"), _save("fourth count.csv", b"wicks\n9\n"),
        page("third count.csv", "type: source\n", f"type: source\nbinary_sha256: {'0' * 64}\n"),
        _save("fifth count.csv", b"wicks\n10\n", "b"), _save("new count.csv", b"wicks\n6\n"), TREE,
    ])
    assert found.differences() == []
    assert found.made >= 3, dict(found.refused)


@needs_engine
def test_a_page_of_the_same_name_elsewhere_changes_no_page(twins: Any, layout: str) -> None:
    """The page, the index and the log name the file by its path or in code marks, never by the shortest link to it."""
    inner = hunt.LAYOUTS[layout]
    others = [f"{inner}Notes/wick order.csv.md", f"{inner}_trash/wick order.csv.md", f"{inner}.hidden/wick order.csv.md", "wick order.csv.md"]
    found = twins(layout, [
        *({"tool": hunt.DISK, "arguments": {"path": path, "text": "# Another order\n"}} for path in others),
        _save("wick order.csv", b"wicks\n40\n", title="Wick order"), TREE,
    ])
    assert found.differences() == []
    assert found.made == 1, dict(found.refused)


@needs_engine
def test_a_folder_that_takes_no_file_leaves_the_upload_for_the_next_call(twins: Any) -> None:
    """A read-only folder: nothing is stored or lost, and the same upload is saved once the folder takes files again."""
    folder = "Evidence/Harbor watch/Lamp logs"
    steps = [_save("first.csv", b"wicks\n1\n"), {"tool": MODE, "arguments": {"path": folder, "mode": 0o500}}, _save("second.csv", b"wicks\n2\n"),
             {"tool": MODE, "arguments": {"path": folder, "mode": 0o700}}, _save("second.csv", b"wicks\n2\n"), TREE]
    found = twins("root", steps)
    assert found.differences() == [f"{hunt.CASE}#2: the engine made no save, for a reason of the run and not of the save: store_error"]
    assert (found.made, found.refused["store_error"]) == (2, 1), "the first and the last save are the engine's"
    assert f"{folder}/second.csv" in found.engine["steps"][-1]["reply"]["seen"]


@needs_engine
def test_a_file_that_was_placed_too_late_for_the_engine_is_python_s_to_save(twins: Any, layout: str) -> None:
    """A file that no row names, whose name the save of the same call would then find taken, and a save that is lost."""
    steps = [_save("first.csv", b"wicks\n1\n"), {"tool": LATE, "arguments": {"ends": False}},
             _save("second.csv", b"wicks\n2\n", scope="Pier watch"), {"tool": LATE, "arguments": {"ends": True}}, _save("third.csv", b"wicks\n3\n"), TREE]
    found = twins(layout, steps)
    assert found.differences() == [f"{hunt.CASE}#2: the engine made no save, for a reason of the run and not of the save: files_unsettled"]
    assert (found.made, found.refused["files_unsettled"]) == (2, 1), "the first and the last save are the engine's"


STEMS = [*hunt.STEMS[:-2], "keeper\N{FULLWIDTH APOSTROPHE}s", "\N{FULLWIDTH AMPERSAND}amp\N{FULLWIDTH SEMICOLON}", "\N{FULLWIDTH LATIN CAPITAL LETTER A}b",
         "a\N{LINE SEPARATOR}b", "a\N{NEXT LINE}b"]
#: What a file of each ending can hold. A file gets one of its own lines, so that no two are alike.
CONTENTS: dict[str, list[str]] = {
    ".csv": ["buoy,tons\nnorth,{n}\n", "a;b\n1;{n}\n", "\ufeffbuoy\n{n}\n", "buoy\r\n{n}\r\n", "\"a\nb\",{n}\n", "[x],[[y]]\n1,{n}\n", "a,a\n1,{n}\n"],
    ".CSV": ["buoy\n{n}\n"],
    ".tsv": ["buoy\ttons\nnorth\t{n}\n"],
    ".json": ["[{{\"a\": {n}}}]", "{{\"a\": {{\"b\": [{n}]}}}}", "[{{\"a\": 1}}, {{\"b\": {n}}}]", "{{broken {n}", "[]{n}", "{{\"#x|y\": [{{\"z\": {n}}}]}}"],
    ".yaml": ["a: {n}\n", "a: `{n}`\n---\nb: 2\n", "# {n}\n\n\n\n", "a: |\n  ```\n  {n}\n", "due: 2026-04-01\nn: {n}\n", "a: \u200d{n}\n"],
    ".xml": ["<a n=\"{n}\">&amp;</a>", "<!-- {n} -->"],
    ".toml": ["[a]\nn = {n}\n", "[[a]]\nn = {n}\n"],
    ".jsonl": ["{{\"a\": {n}}}\n{{\"a\": 2}}\n"],
    ".txt": ["Rope {n}\n", "\r\n{n}\r", "[[Harbor tide log]] {n}"],
    ".log": ["{n}\x00\x07\n"],
    ".dat": ["{n}"],
    ".html": ["<p>{n}</p>"],
    ".md": ["# {n}\n"],
}


def generate(seed: str, layout: str, count: int) -> list[dict[str, Any]]:
    """The steps that ``seed`` draws: uploads that are kept, and between them what a person's hands do to the folders."""
    draw = random.Random(seed)  # noqa: S311 - the same steps for the same seed
    scopes, categories = [*draw.sample(hunt.SCOPES, 2), "Harbor watch"], draw.sample(hunt.CATEGORIES, 2)
    steps: list[dict[str, Any]] = []
    saves: list[dict[str, Any]] = []
    while len(steps) < count:
        number, suffix = draw.randint(1, 10**6), draw.choice([*CONTENTS, ".csv", ".json", ".yaml", ".txt"])
        content = draw.choice(CONTENTS[suffix]).format(n=number).encode()
        if draw.random() < 0.1:
            content = draw.choice([b"\xff\xfe", b"\x81", b"\xc3("]) + content
        name = f"{draw.choice(STEMS)} {number % 90}{suffix}"
        more: dict[str, Any] = {"scope": draw.choice(scopes), "category": draw.choice(categories)}
        if draw.random() < 0.5:
            more["description"] = draw.choice(["", " ", "\n"]) + draw.choice([" ", "\n", "\n\n"]).join(
                draw.sample([*hunt.PARTS, "a\u2028b", "a\u2029b", "a\u0085b"], draw.randint(1, 3)))
        if draw.random() < 0.4:
            more["title"] = draw.choice([*hunt.TITLES, "a\u2028b"])
        if draw.random() < 0.15:
            more["domain"] = draw.choice(["equipment", "health", "travel"])
        if saves and draw.random() < 0.2:  # a file again, or another one whose name is the same but for its letters
            other = draw.choice(saves)["arguments"]
            old = other["held"]["name"]
            how = draw.randrange(4)
            name = [name, old, old.swapcase(), unicodedata.normalize("NFD", old)][how]
            content = bytes.fromhex(other["held"]["hex"]) if how == 0 else content
            more |= {"scope": other["scope"], "category": other["category"]}
        if saves and draw.random() < 0.15:
            old = draw.choice(saves)["arguments"]
            path = f"{hunt.LAYOUTS[layout]}Evidence/{old['scope']}/{old['category']}/{name}"
            steps.append({"tool": hunt.DISK, "arguments": {"path": path, "text": "by hand\n"}})
        if name.endswith(".jsonl"):  # the comparison reads each such file as a log, whose lines are UTF-8
            content = content.decode("utf-8", "ignore").encode()
        step = _save(name, content, str(len(steps)), content_type=draw.choice(["text/csv", "", None, " text/plain ", "application/octet-stream"]),
                     worker=draw.random() < 0.9, **more)
        saves.append(step)
        steps.append(step)
    return [*steps, TREE]


@needs_engine
@pytest.mark.parametrize("seed", hunt.SEEDS or ["harbor files"])
def test_random_files_leave_what_python_leaves(twins: Any, layout: str, seed: str) -> None:
    """A row, a byte, a mode or an answer that the engine gives and Python does not, in one run of the generator."""
    found = twins(layout, generate(f"{seed} {layout}", layout, 40 if hunt.SEEDS else 14))
    assert found.differences() == []
    assert found.python["steps"][-1]["reply"]["seen"], "the run compared no tree of evidence"
    assert found.made >= 3, f"the run compared next to nothing: the engine refused {dict(found.refused)}"
    audit = found.engine["audit"]
    assert (audit["state"], audit["saves_unread"]) == ("checked_pages_equal", {}), audit

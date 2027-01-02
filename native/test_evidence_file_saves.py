"""The engine keeps an uploaded file as an original with its page beside it, as Python does: the same rows, bytes and answer.

Three parts: each case of `write_conformance.cases_evidence_files` with the reason of each save that Python keeps, what
the door holds before the core is asked and lets go after it, and random saves on the twins of `test_evidence_save_hunt.py`.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_evidence_file_saves.py``.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import pickle
import random
import sys
import time
import unicodedata
from collections.abc import Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import patch

import test_evidence_save_hunt as hunt  # its folder is on the path, or is that of this script

#: A step of this file: another mode for a folder, which it needs back before the run ends.
MODE = "a folder's mode"
#: A step of this file: the service places files in time, and the engine hears of it too late, until the step says so.
LATE = "a late answer"


# --- the child: one twin ----------------------------------------------------------------------


def child(argv: list[str]) -> int:
    """`test_evidence_save_hunt.child`, where a step names an upload by what it holds, and `MODE` and `LATE` are steps too."""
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
            uploads = held if isinstance(held, list) else [held]
            if "previews" in uploads[0]:
                cases_evidence_files._preview(uploads[0]["previews"])
            cases_evidence_files._worker(uploads[0]["worker"])
            files = []
            for item in uploads:
                file = cases_evidence_files._held(
                    item["name"], bytes.fromhex(item["hex"]), item["mark"], item["type"], lane=step.tool.removeprefix("save_"))
                if item["type"] is None:
                    file.pop("mime_type", None)
                files.append(file)
            source, preborrowed = arguments.get("source"), arguments.get("preborrowed")
            arguments = {**{name: value for name, value in arguments.items() if name not in ("held", "source", "preborrowed")},
                         "files": files}
            if source is not None:  # what the Source of this file says of itself at the commit, as `link_comments` reads it
                with client_artifacts.evidence_source_access(lambda: (source["protected"], source["classes"])):
                    return await product(self, at, step, arguments)
            if preborrowed is not None:
                with _source_access(preborrowed):
                    return await product(self, at, step, arguments)
        return await product(self, at, step, arguments)

    candidate.Python.call = call
    return hunt.child(argv)


@contextmanager
def _source_access(preborrowed: bool) -> Iterator[None]:
    from evermatter import (
        client_artifacts,
        save_route,
        sensitivity_classes,
        vault,
        write_intake_inputs,
    )
    from evermatter.governance import raw_protection

    run, ask = save_route.run, save_route._ask
    asked = False

    def asking(*args: Any, **kwargs: Any) -> Any:
        nonlocal asked
        asked = True
        return ask(*args, **kwargs)

    def restricted(manager: Any, command: Any, injected: tuple[Any, ...], arguments: dict[str, Any], **keys: Any) -> Any:
        root = Path(injected[0])
        boundary = manager._mutation_coordinator_for(root)
        resolved = 0

        def resolve() -> tuple[bool, list[str]]:
            nonlocal resolved
            assert boundary.current_thread_holds_boundary()
            resolved += 1
            return True, ["health"]

        files = arguments["files"]
        with ExitStack() as stack:
            if preborrowed:
                borrowed = stack.enter_context(write_intake_inputs.borrow_source(root, files, lane="evidence"))
                stack.enter_context(write_intake_inputs.source_attempt(root, borrowed))
            stack.enter_context(client_artifacts.evidence_source_access(resolve))
            leaf, terminal = run(manager, command, injected, arguments, **keys)
        assert [row["state"] for row in leaf["files"]] == ["stored"] * len(files)
        for row in leaf["files"]:
            assert raw_protection.marked(row["stored_path"])
            page, _guard = vault.read_guarded_text(root, root / row["sidecar_path"])
            fields, _body, _marker = vault.parse_frontmatter(page)
            assert fields[raw_protection.FIELD][raw_protection.ARTIFACT_PATH_KEY] == row["stored_path"]
            assert fields[sensitivity_classes.FIELD] == ["health"]
        assert resolved == len(files)
        assert not asked
        return leaf, terminal

    with patch.object(save_route, "run", restricted), patch.object(save_route, "_ask", asking):
        yield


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
from write_conformance.cases_source_files import _JPEG_WITH_EXIF, _PNG  # noqa: E402
from write_conformance.sources import START  # noqa: E402

from evermatter import (  # noqa: E402
    capture_metadata,
    client_artifacts,
    commands,
    held_uploads,
    media_capacity,
    media_previews,
    media_processing,
    preserve,
    save_audit,
    save_route,
    save_state_evidence,
    save_state_files,
    source_taxonomy,
    write_intake_inputs,
    write_intake_pins,
)
from evermatter import vault as vault_module  # noqa: E402
from evermatter.cli_ops import OpError  # noqa: E402
from evermatter.governance import raw_protection  # noqa: E402
from evermatter.stored_rows import STORE, Address  # noqa: E402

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
    "save_evidence_file/full_log": set(),
}
# Last photo steps in each case, before the final read or custody check.
PHOTO_WRITERS = {"text": (slice(-5, -1), [None] * 4), "given_back": (slice(-6, -1), [None, *["args_unported"] * 4]),
                 "settled": (slice(-4, -2), [None, "args_unported"])}

#: The steps that keep two files in one call. The engine derives with each file and Python once for both, so the count of the
#: derivations (`graph_meta`) differs there, and nothing else may.
COUNTED = {"save_evidence_file/given_back": (5, 9)}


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
    counted = {"graph_meta.value:value": [f"{case}#{step}" for step in COUNTED[case]]} if case in COUNTED else {}
    found = {name: [step.split()[0] for step in kind["steps"]] for name, kind in board["classes"].items()}  # without the layout
    if counted:  # the count, and its copy for the links of the units
        assert board["classes"]["graph_meta.value:value"]["diffs"] == 2 * len(COUNTED[case])
    assert (code, found, board["broken"]) == (int(bool(counted)), counted, []), "\n".join(capsys.readouterr())
    made = board["layouts"][layout]["commits"]
    assert made.pop("core") > 0
    assert {name.removeprefix("Python: save_evidence ") for name in made} == KEPT_BY_PYTHON[case]
    if expected := PHOTO_WRITERS.get(case.rsplit("/", 1)[1]):
        positions, reasons = expected
        [trial] = (tmp_path / "out").rglob("candidate.pickle")
        steps = pickle.loads(trial.read_bytes())["steps"]  # noqa: S301 - generated by this run
        assert [step["python_made"] for step in steps[positions]] == reasons
    for audit in board["audits"].values():
        assert (audit["state"] in save_audit.SOUND, audit["saves_unread"]) == (True, {}), audit


# --- what the hook holds ----------------------------------------------------------------------


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder for held uploads, whose caller is known."""
    monkeypatch.setattr(held_uploads, "caller_bindings", lambda _who: ("an invented caller",))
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
    "winch.html", "winch.srt", "winch.eml", "winch.ics", "winch.pdf", "winch.mp3", "winch.docx", "winch.asice", "winch",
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


@pytest.mark.parametrize("camera", ["stated", "missing", "unreadable"])
def test_a_photo_without_camera_data_is_warned_of_before_its_job(root: Path, monkeypatch: pytest.MonkeyPatch, camera: str) -> None:
    """Python looks at the file under the name that it has in the vault. A look that fails costs neither the job nor the upload."""
    monkeypatch.setattr(media_processing, "_RUNTIME_UNAVAILABLE", {})
    original = root / "Evidence/Harbor watch/Winches/winch.jpg"

    def lacks(*asked: Any) -> bool:
        assert asked == (root, original, "winch.jpg")
        if camera == "unreadable":
            raise RuntimeError("an invented fault")
        return camera == "missing"

    monkeypatch.setattr(capture_metadata, "lacks_camera_metadata", lacks)
    monkeypatch.setattr(client_artifacts, "_schedule_media", lambda _manager, _root, path, warnings, **_: warnings.append(f"job: {path}"))
    monkeypatch.setattr(client_artifacts, "_name_tables", lambda *_: None)
    monkeypatch.setattr(commands, "_note_committed_artifact_targets", lambda _leaf: None)
    monkeypatch.setattr(commands, "_carrying_batch_advisories", lambda _root, leaf: leaf)
    file, path = _upload(root, "winch.jpg"), original.relative_to(root).as_posix()
    row = {"stored_path": path, "path": path, "file_id": file["file_id"], "outcome": "stored", "warnings": ["No cite"]}
    terminal = {"warnings_count": 1, "leaf_result": {"summary": {"stored": 1, "already_stored": 0, "failed": 0}, "files": [row]}}
    with _hold(root, _call(file)) as filed:
        filed.follow(terminal)
    said = [preserve.NO_CAMERA_METADATA_WARNING] if camera == "missing" else []
    assert row["warnings"] == [*said, f"job: {path}", "No cite"], "Python words them in this order"
    assert (terminal["warnings_count"], _is_held(root, file)) == (len(row["warnings"]), False)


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
    {"files": 1}, {"files": 0}, {"scope": " "}, {"category": None}, {"text": "Nine"}, {"name": "winch.csv"}, {"upload": {}},
    {"sensitivity": ["health"]}, {"options": {"adoption": {}}}, {"options": {"archive": "members"}},
    {"options": {"transcriptions": []}}, {"options": {"raw_protection": False}},
], ids=str)
def test_any_other_call_is_left_as_it_is(root: Path, more: dict[str, Any]) -> None:
    files = [_upload(root), _upload(root, "winch-plan.csv")]
    call = _call(files[0], **more)
    if "files" in more:  # with one that is fetched, after so many uploads
        fetched = {"download_url": "https://winches.invalid/list.csv", "file_id": "winch"}
        call["files"] = [*files[:more["files"]], fetched]
    with _hold(root, call) as filed:
        assert (filed.state, write_intake_inputs.current_source_attempt(root)) == (None, None)
        assert all(_is_held(root, file) for file in files)


def test_the_copies_of_a_queued_save_are_left_as_they_are(root: Path) -> None:
    queued = {"version": 1}
    with write_intake_inputs.source_attempt(root, queued), _hold(root, _call(_upload(root))) as filed:
        assert (filed.state, write_intake_inputs.current_source_attempt(root)) == (None, queued)


@pytest.mark.parametrize("name", ["winch-list.csv", "winch.jpg"])
@pytest.mark.parametrize("is_claimed", [False, True])
def test_a_file_that_takes_the_protection_of_its_source_is_not_stated(root: Path, name: str, is_claimed: bool) -> None:
    """The core would file the comments of a protected video for everyone. The Source is read at the commit, not here."""
    def early() -> tuple[bool, list[str]]:
        raise AssertionError("the Source was read before the commit")

    call = _call(_upload(root, name))
    with ExitStack() as stack:
        if is_claimed:
            borrowed = stack.enter_context(write_intake_inputs.borrow_source(root, call["files"], lane="evidence"))
            stack.enter_context(write_intake_inputs.source_attempt(root, borrowed))
        with _hold(root, call) as filed:
            assert filed.state is not None
        with client_artifacts.evidence_source_access(early), _hold(root, call) as filed:
            assert filed.state is None


@pytest.mark.parametrize("lane", ["source", "evidence"])
def test_an_upload_that_draws_on_commit_credit_stays_with_python(root: Path, lane: str) -> None:
    file = _upload(root, lane=lane)
    holder, call = (
        (save_state_files.hold, {"title": "Winch list", "source_kind": "app-note", "files": [file]})
        if lane == "source" else (save_state_files.hold_evidence, _call(file))
    )
    with media_capacity.commit_credit("invented session"), holder(None, root, call) as filed:  # type: ignore[arg-type]
        assert (filed.state, filed.parts) == (None, None)
        assert _is_held(root, file)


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


# --- random saves ------------------------------------------------------------------------------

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
@pytest.mark.parametrize(("name", "content", "content_type"), [
    ("winch talk.json", b'{"winch": 4, "anchor": 9}', "application/json"), ("winch view.png", _PNG, "image/png")])
def test_what_belongs_to_a_protected_source_is_protected_as_python_does(twins: Any, name: str, content: bytes, content_type: str) -> None:
    found = twins("root", [_save(name, content, content_type=content_type,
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
@pytest.mark.parametrize("ending", [".csv", ".png"])
@pytest.mark.parametrize("named", READONLY)
def test_one_file_that_a_rule_makes_readonly_is_refused_as_python_does(twins: Any, named: str, ending: str) -> None:
    """The rule names one path, never its folder. Without it the engine keeps the file."""
    command, path = READONLY[named]
    path = path.replace(".csv", ending)

    def save(title: str, name: str, content: bytes) -> dict[str, Any]:
        step = _save(f"{name}{ending}", content if ending == ".csv" else _PNG + content, content_type=None)
        if command == "save_source":
            step = {"tool": command, "arguments": {"title": title, "source_kind": "app-note", "held": step["arguments"]["held"]}}
        return step

    found = twins("root", [
        save("Pier ropes", "rope", b"rope\n7\n"),
        {"tool": hunt.DISK, "arguments": {"path": "_access.yaml", "text": f"readonly: ['{path}']\n"}},
        save("Pier parts", "winch", b"winch\n4\n"), save("Pier lamps", "anchor", b"anchor\n9\n"), TREE])
    assert found.differences() == []
    assert [step.python_made for step in found.run.steps if step.tool == command] == [None, "governance", "governance"]
    before, refused, after = (str(found.engine["steps"][at]["reply"]) for at in (0, 2, 3))
    assert "READONLY_PROTECTED" in refused or "WRITE_REFUSED" in refused, refused
    assert "'stored': 1" in before
    assert "'stored': 1" in after


def _shown(title: str, name: str, content: bytes) -> dict[str, Any]:
    """A save of a photo as a Source."""
    held = _save(name, content, content_type="image/png")["arguments"]["held"]
    return {"tool": "save_source", "arguments": {"title": title, "source_kind": "app-note", "held": held}}


@needs_engine
@pytest.mark.parametrize("folder", ["Evidence/Harbor watch", "Sources/App notes"])
def test_a_photo_for_a_readonly_folder_is_refused_as_python_does(twins: Any, folder: str) -> None:
    def save(name: str) -> dict[str, Any]:
        if folder.startswith("Sources"):
            return _shown(f"Pier {name}", f"{name}.png", _PNG + name.encode())
        return _save(f"{name}.png", _PNG + name.encode(), content_type="image/png")

    found = twins("root", [
        save("winch"), {"tool": hunt.DISK, "arguments": {"path": "_access.yaml", "text": f"readonly: ['{folder}']\n"}}, save("anchor"), TREE])
    assert found.differences() == []
    assert [step.python_made for step in found.run.steps if step.tool.startswith("save_")] == [None, "governance"]
    refused = str(found.engine["steps"][2]["reply"])
    assert "READONLY_PROTECTED" in refused or "WRITE_REFUSED" in refused, refused


@needs_engine
@pytest.mark.parametrize("previews", [True, False], ids=["previews", "no previews"])
def test_photos_are_named_and_told_apart_as_python_does(twins: Any, layout: str, previews: bool) -> None:
    """A wrong number in a taken name, a kind that is read from the bytes, and a photo that is kept twice."""
    first = _shown("Pier view", "winch.png", _PNG + b"1")
    first["arguments"]["held"]["previews"] = previews
    found = twins(layout, [
        first, _shown("Pier view", "anchor.png", _PNG + b"2"),
        _shown("Pier view", "sail.PNG", _PNG + b"3"),  # its name differs from the first one's in the case alone
        _save("winch.png", _PNG + b"4", content_type="image/png", title="Winch: \"old\" # one", description="A winch by the pier."),
        _save("oar.jpg", _JPEG_WITH_EXIF, content_type="image/jpeg"),
        _save("lamp.png", b"Nine words and no picture", content_type=None), _save("lamp.txt", _PNG + b"5", content_type="image/png"),
        # From here on the name is taken, then taken but for the case, and then the vault holds the bytes.
        _save("winch.png", _PNG + b"6", content_type="image/png"), _save("Winch.PNG", _PNG + b"7", content_type="image/png"),
        _save("again.png", _PNG + b"4", content_type="image/png"), _shown("Another view", "again.png", _PNG + b"1"), TREE,
    ])
    assert found.differences() == []
    made = [step.python_made for step in found.run.steps if step.tool.startswith("save_")]
    assert (made[:7], None in made[7:]) == ([None] * 7, False), made
    paths = [step["reply"]["files"][0]["stored_path"].rpartition("/")[2] for step in found.engine["steps"][:3]]
    assert paths == [f"{START.date()}-pier-view{number}" for number in (".png", "-2.png", "-3.PNG")]
    for twin in (found.python, found.engine):
        body_at = twin["columns"][STORE, "store_pages"].index("body")
        for at, field, content in ((0, "page", _PNG + b"1"), (3, "sidecar_path", _PNG + b"4")):
            step = twin["steps"][at]
            [file] = step["reply"]["files"]
            body = step["changed"][Address(STORE, "store_pages", (file[field],))][body_at]
            fields = vault_module.parse_frontmatter(body.decode())[0]
            expected = hashlib.sha256(content).hexdigest() if previews else None
            assert media_previews.requested_digest(fields, file["stored_path"]) == expected
            if not previews:
                assert "preview_requested_sha256" not in fields
        assert twin["steps"][5]["reply"]["files"][0]["content_type"] == "image/png"


@needs_engine
@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("preborrowed", [False, True])
def test_source_access_is_resolved_under_the_evidence_guard(twins: Any, count: int, preborrowed: bool) -> None:
    step = _save("winch.csv", b"winch\n4\n", preborrowed=preborrowed)
    if count == 2:
        step["arguments"]["held"] = [step["arguments"]["held"], _save("anchor.csv", b"anchor\n5\n")["arguments"]["held"]]
    found = twins("root", [step, TREE])
    assert found.differences() == []
    assert found.refused == {"args_unported": 1}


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
    assert (audit["state"] in save_audit.SOUND, audit["saves_unread"]) == (True, {}), audit

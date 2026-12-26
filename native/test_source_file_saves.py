"""The engine keeps an uploaded file as a Source of its own as Python does: the same rows, bytes and answer.

The comparison is that of `test_served_saves.py`, case by case, with the reason of each save that Python keeps.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks pytest -p conftest native/test_source_file_saves.py``.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pytest
from write_conformance import cases, cli, served

from evermatter import (
    client_artifacts,
    commands,
    corpus_aware,
    embeddings,
    held_uploads,
    save_route,
    save_state_files,
    write_intake_inputs,
    write_intake_pins,
)
from evermatter.cli_ops import OpError
from evermatter.request_budget import ReadBudgetExhausted

pytestmark = pytest.mark.timeout(900)

#: Why the engine hands a save of each case to Python, and nothing for a case that is the engine's whole.
KEPT_BY_PYTHON = {
    "save_source_file/plain": set(),
    "save_source_file/text": set(),
    "save_source_file/odd_bytes": set(),
    "save_source_file/every_field": set(),
    "save_source_file/same_title": set(),
    "save_source_file/given_back": {"args_unported"},
    "save_source_file/text_with_the_bytes": {"args_unported"},
    "save_source_file/doubled_key": {"args_unported"},
    "save_source_file/settled": {"args_unported", "registry_skew"},
    "save_source_file/replaced_and_removed": {"args_unported"},
}


def test_every_case_is_named_here() -> None:
    assert {case.id for case in cases.CASES if case.command == "save_source_file"} == set(KEPT_BY_PYTHON)


@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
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
    assert {name.removeprefix("Python: save_source ") for name in made} == KEPT_BY_PYTHON[case]
    for audit in board["audits"].values():
        assert (audit["state"], audit["saves_unread"], audit["python"]["rows"]["different"]) == ("checked_pages_equal", {}, 0), audit
        assert audit["examples"] == [], audit


# --- what the hook holds ----------------------------------------------------------------------


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder for held uploads, whose caller is known, and a tree that needs no store."""
    monkeypatch.setattr(held_uploads, "_bindings", lambda: ("an invented caller",))
    monkeypatch.setattr(save_state_files.save_state_evidence, "state", lambda _root: {"is_sound": True})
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


def _upload(root: Path, name: str = "winch-list.csv", content: bytes = b"winch\n4\n") -> dict[str, Any]:
    secret = base64.urlsafe_b64encode(name.encode().ljust(32, b"-")[:32]).decode().rstrip("=")
    return held_uploads.hold(root, io.BytesIO(content), lane="source", filename=name, content_type="text/csv",
                             max_bytes=64 << 20, secret=secret)["file"]


def _call(*files: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {"title": "Winch list", "source_kind": "app-note", "files": [*files], **more}


def _row(file: dict[str, Any], *warnings: str) -> dict[str, Any]:
    """What the core's reply says of a kept file."""
    return {
        "file_id": file["file_id"], "outcome": "stored", "stored_path": "Sources/winch-list.csv", "path": "Sources/winch-list.csv",
        "page": "Sources/winch-list.csv.md", "size": 8, "hash": "ab" * 32, "hash_algorithm": "sha256", "media_id": None,
        "content_type": "text/csv", "warnings": [*warnings],
    }


def _is_held(root: Path, file: dict[str, Any]) -> bool:
    return held_uploads.live(root, file["download_url"]) is not None


def test_the_state_names_the_file_where_it_waits(root: Path, let_go: list[bool]) -> None:
    file = _upload(root)
    with save_state_files.hold(None, root, _call(file)) as filed:
        assert filed.state is not None
        assert Path(filed.state["path"]).read_bytes() == b"winch\n4\n"
        said = {name: filed.state[name] for name in ("size", "content_type", "file_id", "name", "suffix", "media", "tree")}
        assert said == {"size": 8, "content_type": "text/csv", "file_id": file["file_id"], "name": "winch-list.csv",
                        "suffix": ".csv", "media": None, "tree": {"is_sound": True}}
        assert not _is_held(root, file)
    assert (let_go, _is_held(root, file)) == ([False], True), "a save that nobody made keeps the upload"


@pytest.mark.parametrize("name", [
    "winch.html", "winch.srt", "winch.eml", "winch.ics", "winch.pdf", "winch.png", "winch.mp3", "winch.docx", "winch.asice", "winch",
])
def test_a_file_that_the_core_does_not_port_is_held_and_not_stated(root: Path, let_go: list[bool], name: str) -> None:
    file = _upload(root, name)
    with save_state_files.hold(None, root, _call(file)) as filed:
        assert filed.state is None
        assert write_intake_inputs.current_source_attempt(root) is not None, "Python would claim the upload again"
    assert (let_go, _is_held(root, file)) == ([False], True)


def test_a_file_above_the_bound_is_not_stated(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(save_state_files, "MAX_BYTES", 7)
    with save_state_files.hold(None, root, _call(_upload(root))) as filed:
        assert filed.state is None


def test_a_state_that_cannot_be_read_leaves_the_save_to_python(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_root: Path) -> dict[str, Any]:
        raise RuntimeError("an invented fault")

    monkeypatch.setattr(save_state_files.save_state_evidence, "state", broken)
    with save_state_files.hold(None, root, _call(_upload(root))) as filed:
        assert filed.state is None


def test_a_source_that_needs_a_blocked_media_update_stays_with_python(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    media = save_state_files.media_processing
    monkeypatch.setattr(media, "_RUNTIME_UNAVAILABLE", {})
    file = _upload(root, "winch-talk.txt", content=b"A winch turns.")
    with save_state_files.hold(None, root, _call(file)) as filed:
        assert filed.state["media"] == "text"
    media.set_media_runtime_unavailable(root, reason="none", next_action="none")
    with save_state_files.hold(None, root, _call(file)) as filed:
        assert filed.state is None


@pytest.mark.parametrize("more", [
    {"files": 1}, {"files": 0}, {"title": " "}, {"source_kind": None}, {"options": {"correction": {}}}, {"options": {"adoption": {}}}, {"options": {"custody_only": True}},
], ids=str)
def test_any_other_call_is_left_as_it_is(root: Path, more: dict[str, Any]) -> None:
    """A correction and an adoption claim their file themselves, another handle would be fetched too early, and a call
    that lacks a field is refused before a file is claimed."""
    files = [_upload(root), _upload(root, "winch-plan.csv")]
    call = _call(files[0], **more)
    if "files" in more:  # with one that is fetched, after so many uploads
        fetched = {"download_url": "https://winches.invalid/list.csv", "file_id": "winch"}
        call["files"] = [*files[:more["files"]], fetched]
    with save_state_files.hold(None, root, call) as filed:
        assert (filed.state, write_intake_inputs.current_source_attempt(root)) == (None, None)
        assert all(_is_held(root, file) for file in files)


def test_the_copies_of_a_queued_save_are_left_as_they_are(root: Path) -> None:
    queued = {"version": 1}
    with write_intake_inputs.source_attempt(root, queued), \
            save_state_files.hold(None, root, _call(_upload(root))) as filed:
        assert (filed.state, write_intake_inputs.current_source_attempt(root)) == (None, queued)


def test_a_file_that_the_intake_holds_is_stated_and_the_intake_lets_it_go(root: Path, let_go: list[bool]) -> None:
    file = _upload(root)
    with write_intake_inputs.borrow_source(root, [file]) as borrowed, write_intake_inputs.source_attempt(root, borrowed):
        with save_state_files.hold(None, root, _call(file)) as filed:
            assert filed.state is not None
        assert (let_go, len(borrowed.files)) == ([], 1)
    assert let_go == [False]


def test_too_many_files_at_once_leave_the_save_to_python(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_arguments: Any, **_options: Any) -> None:
        raise OpError("QUEUED_WRITE_STATUS_UNAVAILABLE", "full", "later")

    monkeypatch.setattr(write_intake_inputs, "borrow_source", full)
    file = _upload(root)
    with save_state_files.hold(None, root, _call(file)) as filed:
        assert (filed.state, write_intake_inputs.current_source_attempt(root)) == (None, None)
    assert _is_held(root, file)


@pytest.mark.parametrize("fails", [False, True], ids=["whole", "a late step fails"])
def test_a_save_of_the_core_spends_the_upload_once(
    root: Path, let_go: list[bool], monkeypatch: pytest.MonkeyPatch, fails: bool,
) -> None:
    """Catches a file that the vault holds and that can still be saved again, also where the media job is refused, and a
    caller who hears of that as of a save that failed."""
    said: list[Any] = []

    def job(_manager: Any, _root: Path, path: str, warnings: list[str], **_how: Any) -> None:
        said.append(path)
        if fails:
            raise ReadBudgetExhausted("an invented fault")  # as a spent budget, which is no `Exception`
        warnings.append("the job waits")

    monkeypatch.setattr(client_artifacts, "_schedule_media", job)
    monkeypatch.setattr(client_artifacts, "_name_tables", lambda _root, row, artifact: row.update(tables=artifact.filename))
    monkeypatch.setattr(commands, "_note_committed_artifact_targets", lambda leaf: said.append(len(leaf["files"])))
    file = _upload(root)
    row = _row(file)
    terminal = {"warnings_count": 0, "leaf_result": {"files": [row], "summary": {"stored": 1, "failed": 0}}}
    with save_state_files.hold(None, root, _call(file)) as filed:
        filed.follow(terminal)
    assert (said, row["tables"]) == (["Sources/winch-list.csv", 1], "winch-list.csv")
    assert terminal["warnings_count"] == (0 if fails else 1)
    assert (let_go, _is_held(root, file)) == ([True], False)


@pytest.mark.parametrize("waits", [False, True], ids=["let go", "waits for the end of the call"])
def test_what_python_let_go_is_not_let_go_again(root: Path, let_go: list[bool], monkeypatch: pytest.MonkeyPatch, waits: bool) -> None:
    file = _upload(root)
    with save_state_files.hold(None, root, _call(file)):
        borrowed = write_intake_inputs.current_source_attempt(root)
        assert isinstance(borrowed, write_intake_inputs.BorrowedSource)
        artifact = borrowed.files[0]
        if waits:
            waiting = write_intake_pins.Waiting(
                artifact.reference, artifact.path, artifact.size, artifact.sha256, artifact.content_type, artifact.filename,
                lambda: None, None, None)
            monkeypatch.setattr(write_intake_pins, "waiting", lambda: (waiting,))
        else:
            client_artifacts._release_staged(root, borrowed.files, [None])
    assert (let_go, _is_held(root, file)) == (([], False) if waits else ([False], True))


def test_a_save_that_waits_refuses_no_other_borrower(root: Path) -> None:
    """The intake checks fetched files under a bound of its own. A third file here goes to Python, which has none."""
    files = [_upload(root, f"winch-{number}.csv") for number in range(4)]
    def held(file: dict[str, Any]) -> AbstractContextManager[Any]:  # as `hold` borrows, without the attempt that it sets
        return write_intake_inputs.borrow_source(root, [file], slots=save_state_files._SLOTS)

    with held(files[0]), held(files[1]):
        with write_intake_inputs.borrow_source(root, [files[2]]) as borrowed:
            assert borrowed.refusals == [None]
        with save_state_files.hold(None, root, _call(files[3])) as third:
            assert third.state is None
    with save_state_files.hold(None, root, _call(files[3])) as again:
        assert again.state is not None


def test_a_save_whose_end_is_unknown_leaves_the_upload_for_a_retry(root: Path, let_go: list[bool]) -> None:
    """The vault may hold the file by then. The retry finds it by its bytes, and an upload that is gone would not let it ask."""
    file = _upload(root)
    with pytest.raises(OpError), save_state_files.hold(None, root, _call(file)) as filed:
        assert filed.state is not None
        raise OpError("COMMIT_UNKNOWN", "an invented end", "Send it again.")
    assert (let_go, _is_held(root, file)) == ([False], True)


@pytest.mark.parametrize("is_on", [True, False], ids=["vectors", "no vectors"])
def test_a_file_whose_title_is_near_to_a_source_says_so(root: Path, monkeypatch: pytest.MonkeyPatch, is_on: bool) -> None:
    """The core has no vectors: without this the person hears nothing of a Source that they have already."""
    near = "Sources/winches-of-old.csv.md"
    digest = hashlib.sha256(b"winch\n4\n").hexdigest()
    told = f"- Original filename: `winch-list.csv`\n- SHA-256: `{digest}`\n- Bytes: 8"
    asked: list[Any] = []

    def cosines(_root: Path, **draft: Any) -> dict[str, float]:
        asked.append(draft)
        return {near: 0.97, "Sources/winch-list.csv.md": 1.0}

    def found(_root: Path, *, self_path: str, precomputed: dict[str, float], **_draft: Any) -> list[str]:
        return [path for path in precomputed if path != self_path]

    if is_on:
        monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
        monkeypatch.setattr(embeddings, "backend_disabled", lambda: None)  # also where no encoder is installed
    else:
        monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setattr(corpus_aware, "_best_cosine_per_file", cosines)
    monkeypatch.setattr(corpus_aware, "detect_duplicates", found)
    monkeypatch.setattr(corpus_aware, "detect_contradictions", lambda *_arguments, **_options: [])
    monkeypatch.setattr(corpus_aware, "emit_write_advisory_groups", lambda _root, *, groups, **_options: [
        f"{kind}: {path}" for kind, paths in groups for path in paths])
    monkeypatch.setattr(client_artifacts, "_schedule_media", lambda *_arguments, **_options: _arguments[3].append("the job waits"))
    monkeypatch.setattr(client_artifacts, "_name_tables", lambda *_arguments: None)
    monkeypatch.setattr(commands, "_note_committed_artifact_targets", lambda _leaf: None)
    file = _upload(root)
    row = _row(file, "a name was cut")
    terminal = {"warnings_count": 1, "leaf_result": {"files": [row], "summary": {"stored": 1, "failed": 0}}}
    with save_state_files.hold(None, root, _call(file)) as filed:
        filed.follow(terminal)
    said = [f"near-duplicate: {near}"] if is_on else []
    assert row["warnings"] == ["a name was cut", *said, "the job waits"], "Python words them in this order"
    assert terminal["warnings_count"] == len(row["warnings"])
    assert asked == ([{"title": "Winch list", "body": told, "strict": True}] if is_on else [])


def test_the_hook_is_the_one_of_the_route() -> None:
    with save_route._FILED["save_source"](None, Path("vault"), {"files": []}) as filed:  # type: ignore[arg-type]
        assert filed.state is None

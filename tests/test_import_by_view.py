"""A staged import lists and copies only what its caller may see, and nobody hears that a file is gone when it is only hidden."""

from __future__ import annotations

import json
import shutil
import uuid
from pathlib import Path

import pytest
from conftest import FIXTURE_VAULT, initialize_vault_state_offline
from test_adoption_consume import PDF, _adopt, _finish
from test_adoption_rename import _job_stage, _stop_after_the_rename_of
from test_app_export_import import _private_journal_folder as _private_journal_folder
from test_app_export_import import claude_conversation, file_to_done
from test_app_export_import import vault as vault
from test_derived_identifier_egress import (
    KB,
    RULE_ID,
    SCOPE_ID,
    _call,
    _materialize,
    _reset,
    _writer,
)
from test_derived_identifier_egress import granted_writer as granted_writer
from test_kept_speech_adoption import _stage, _transcribed
from test_kept_speech_adoption import long_transcripts as long_transcripts
from test_kept_speech_adoption import owner as owner
from test_takeout_sidecars import ALBUM, photo, sidecar, stage_takeout

from evermatter import (
    adoption_run,
    cloud_import_job,
    export_expansion,
    export_sidecars,
    import_filing,
    import_stage,
    import_upload,
    import_windows,
    kept_speech,
)
from evermatter.cloud_import import ArchiveRefused
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope

pytestmark = pytest.mark.timeout(300)
GUEST = RequestPrincipal(audience_id="external", surface="mcp", resolved=True)
WAYS = pytest.mark.parametrize("way", ("rule", "excluded"))


def _hide(vault: Path, way: str, *paths: str) -> None:
    if way == "excluded":
        (vault / KB / "_access.yaml").write_text("excluded:\n" + "".join(f"  - {json.dumps(path)}\n" for path in paths), encoding="utf-8")
    for folder, text in {
        "scopes": f"id: {SCOPE_ID}\nname: Withheld\npaths: {json.dumps(paths if way == 'rule' else ['Notes/Nowhere/**'])}\n",
        "rules": f'id: {RULE_ID}\nscope_ids: ["{SCOPE_ID}"]\naudience: external\nceiling: 0\n',
    }.items():
        (vault / KB / "_Governance" / folder).mkdir(parents=True, exist_ok=True)
        (vault / KB / "_Governance" / folder / "w.yaml").write_text(f"governance_version: 1\n{text}", encoding="utf-8")
    _reset()


@WAYS
def test_a_stage_lists_no_hidden_member_to_a_restricted_caller(way: str, vault: Path) -> None:  # noqa: F811
    opened, plan = "box/open.md", "box/plan.md"
    import_id = stage_takeout(vault, {opened: b"# Open\n\nPlain words.\n", plan: b"# Plan\n\nMarmalade.\n"})
    stage = f"_Imports/{import_id}"
    _hide(vault, way, f"{stage}/{plan}")

    with request_scope(GUEST):
        assert [path for path, _size in import_stage.seen_files(vault, import_id)] == [opened]
        listed = [member["path"] for window in import_windows.census(vault) for member in window.members]
        scanned = [row["path"] for row in adoption_run.walk_inventory(vault, path=stage)[0]]
    assert (listed, scanned) == ([opened], [f"{stage}/{opened}"])


@pytest.mark.parametrize("include_hidden", (True, False))
@WAYS
def test_a_link_to_a_hidden_place_reads_like_a_link_to_nothing(way: str, include_hidden: bool, granted_writer: None, tmp_path: Path) -> None:  # noqa: F811
    """Neither the row of the link, nor its size, nor the skipped folders of the scan summary tell the two apart."""
    guest = _writer("external")
    vault = _materialize(tmp_path / "vault", {}, "external", "Closed,Closed/**" if way == "rule" else "Notes/Nowhere/**")  # noqa: F811
    (vault / "Closed" / "deep").mkdir(parents=True)
    (vault / "Closed" / "shut.md").write_text("# Shut\n\nMarmalade.\n", encoding="utf-8")
    (vault / "Old").mkdir()
    (vault / "Old" / "open.md").write_text("# Open\n\nPlain words.\n", encoding="utf-8")
    for name, place in {"folder": "Closed", "below": "Closed/deep", "file.md": "Closed/shut.md", ".dot": "Closed"}.items():
        (vault / "Old" / name).symlink_to(f"../{place}")
    only = vault / "_Imports" / str(uuid.uuid4()) / "only"
    only.mkdir(parents=True)
    (only / "link").symlink_to("../../../Closed")
    if way == "excluded":
        (vault / KB / "_access.yaml").write_text("excluded:\n  - Closed\n", encoding="utf-8")
    _reset()

    def told() -> list[object]:
        parts, answers = ("inventory", "hidden_files_skipped", "scan_summary"), []
        for scans, reads in ((guest, guest), (None, guest), (None, None)):
            with library_scope() if scans is None else request_scope(scans):
                run_id = adoption_run.start(vault, path="Old", include_hidden=include_hidden)["run_id"]
            with library_scope() if reads is None else request_scope(reads):
                run = adoption_run.status(vault, run_id=run_id)
            answers.append({part: run.get(part) for part in parts})
        with request_scope(guest):
            assert adoption_run._collection_of(vault, f"_Imports/{only.parent.name}", None, None)["root"] == f"_Imports/{only.parent.name}"
        # A rule hides nothing from the owner, who is told what is there.
        return answers if way == "excluded" else answers[:2]

    there = told()
    shutil.rmtree(vault / "Closed")
    assert there == told()
    assert {Path(row["path"]).name for row in there[0]["inventory"]} >= {"open.md", "folder", "below", "file.md"}


@pytest.mark.parametrize(("way", "hidden"), (("rule", "page"), ("excluded", "page"), ("excluded", "parts")))
def test_a_recording_brings_no_transcript_that_its_caller_may_not_see(
    way: str, hidden: str, owner: Path, long_transcripts: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plan examines the page beside a recording, and the copy loads it again: the page can be hidden between them.

    A rule decides a part by its page, so only the access file closes the parts alone.
    """
    binary, page = _transcribed(owner, monkeypatch, "talk.m4a", lines=40)
    vault = tmp_path / "vault"  # noqa: F811
    shutil.copytree(FIXTURE_VAULT, vault)
    initialize_vault_state_offline(vault, source="import by view")
    staged = _stage(vault, binary, page)

    def examined() -> object:
        return kept_speech.examine(vault, staged["page"], media_type="audio", expect=None)

    with library_scope():
        planned = examined()
    assert isinstance(planned, kept_speech.Examined) and planned.pages > 1
    record = {
        "page": staged["page"], "pages": planned.pages, "content_sha256": planned.content_sha256, "media_type": "audio",
        "recording_sha256": planned.sha256, "recording_bytes": planned.size,
    }
    with request_scope(GUEST):
        assert kept_speech.load(vault, record)
    _hide(vault, way, staged[hidden])
    with request_scope(GUEST):
        assert isinstance(examined(), kept_speech.Unpaired)
        with pytest.raises(kept_speech.Changed):
            kept_speech.load(vault, record)


@WAYS
def test_nobody_is_told_to_let_go_of_a_source_that_can_be_the_only_copy(way: str, vault: Path) -> None:  # noqa: F811
    """A view leaves members out. Only a caller who reads of every member may hear that nothing is left."""
    shut = "box/shut.md"
    import_id = stage_takeout(vault, {"box/open.md": b"# Open\n\nPlain words.\n", shut: b"# Shut\n\nMarmalade.\n"})

    def told(who: RequestPrincipal | None) -> tuple[dict, list[str]]:
        with library_scope() if who is None else request_scope(who):
            listing = import_windows.report(vault)["import_windows"]
            return listing["keep_source"], [member["path"] for window in import_windows.census(vault) for member in window.members]

    plain = told(GUEST)[0]
    _hide(vault, way, f"_Imports/{import_id}/{shut}")
    assert told(GUEST) == (plain, ["box/open.md"])
    keep, members = told(None)
    assert keep["keep"] and sorted(members) == ["box/open.md", shut]

    cloud_import_job.discard(vault, import_id)
    keep, members = told(None)
    assert keep["keep"] and sorted(members) == ["box/open.md", shut]
    assert told(GUEST)[0] == plain
    assert plain["keep"] and shut not in json.dumps(told(GUEST))


def test_the_owner_reads_of_an_excluded_file_that_a_finished_run_leaves(vault: Path) -> None:  # noqa: F811
    import_id = stage_takeout(vault, {"box/open.md": b"# Open\n\nPlain words.\n", "box/shut.md": b"# Shut\n\nMarmalade.\n"})
    stage = f"_Imports/{import_id}"
    _hide(vault, "excluded", f"{stage}/box/shut.md")
    with library_scope():
        run = _adopt(vault, stage)[0]
        left = _finish(vault, run)["finish"]["residual"]
    assert left["unfiled"]["files"] == 1, left


@pytest.mark.parametrize("hide", (True, False))
@WAYS
def test_an_import_by_a_restricted_caller_offers_no_discard(way: str, hide: bool, granted_writer: None, tmp_path: Path) -> None:  # noqa: F811
    """Only the sidecars are left to see, and each was filed with its photo: nothing in the reply may say that the stage can go."""
    shut = "box/shut.md"
    # The writer's boundary pins the scopes that the vault begins with, so the rule is there before the stage.
    ruled = f"_Imports/*/{shut}" if hide and way == "rule" else "Notes/Nowhere/**"
    vault = _materialize(tmp_path / "vault", {}, "external", ruled)  # noqa: F811
    members = {f"{ALBUM}/{name}": photo(name) for name in ("IMG_1.jpg", "IMG_2.jpg")}
    members |= {f"{ALBUM}/{name}.json": sidecar(name, caption="Quay") for name in ("IMG_1.jpg", "IMG_2.jpg")}
    import_id = stage_takeout(vault, {**members, shut: b"# Shut\n\nMarmalade.\n"})
    if hide and way == "excluded":
        (vault / KB / "_access.yaml").write_text(f"excluded:\n  - _Imports/{import_id}/{shut}\n", encoding="utf-8")
    asked = {"path": f"_Imports/{import_id}"}
    for _call_number in range(40):
        reply = _call(vault, _writer("external"), "adoption_studio", action="file", response_detail="full", **asked)
        if reply.get("filing") != "working":
            break
        asked = {"continuation": reply["continuation"]}
    assert reply.get("filing") == "done", reply
    with library_scope():
        later = adoption_run.status(vault, run_id=reply["run_id"])
    assert (vault / "_Imports" / import_id / shut).exists() is hide
    assert "import_discard" not in json.dumps(reply)
    assert "only the owner's own file call on this folder says what is left" in json.dumps(reply)
    # The owner who reads the run later reads what is left now, of every file.
    residual = later["finish"]["residual"]
    assert residual["files"] == 2 + hide and residual["unfiled"]["files"] == int(hide), residual
    assert (" review" in residual["summary"]) is hide and "import_discard" in residual["discard"], residual


@WAYS
def test_a_stage_gives_a_restricted_caller_nothing_of_a_hidden_member(way: str, vault: Path) -> None:  # noqa: F811
    export, caption, plan = "chat/conversations.json", f"{ALBUM}/IMG_1.jpg.json", "box/plan.md"
    members = {
        "box/open.md": b"# Open\n\nPlain words.\n", f"{ALBUM}/IMG_1.jpg": photo("IMG_1.jpg"), plan: b"# Plan\n\nMarmalade.\n",
        caption: sidecar("IMG_1.jpg", caption="Marmalade caption"),
        export: json.dumps([claude_conversation(number) for number in range(3)]).encode(),
    }
    import_id = stage_takeout(vault, members)
    _hide(vault, way, *(f"_Imports/{import_id}/{name}" for name in (export, caption, plan)))

    with request_scope(GUEST):
        while export_expansion.expand(vault, import_id, keep_going=lambda: True):
            pass
        assert export_sidecars.photo_facts(vault, import_id, {f"{ALBUM}/IMG_1.jpg"}) == {}
        listed = [member["path"] for window in import_windows.census(vault) for member in window.members]
        scanned = [row["path"] for row in adoption_run.walk_inventory(vault, path=f"_Imports/{import_id}")[0]]
    assert not {export, caption, plan} & set(listed)
    assert sorted(scanned) == [f"_Imports/{import_id}/{name}" for name in (f"{ALBUM}/IMG_1.jpg", "box/open.md")]
    derived = [path for path, _size in import_stage.staged_files(vault, import_id) if path not in members]
    assert derived == [], "the export made transcripts for a caller who may not see it"


@pytest.mark.parametrize("closed", (True, False))
def test_a_missing_export_and_a_missing_sidecar_are_not_hidden_ones(closed: bool, vault: Path) -> None:  # noqa: F811
    """An access file gives its owner a view. The view says which paths are closed, and never which files exist."""
    export, caption = "conversations.json", f"{ALBUM}/IMG_1.jpg.json"
    import_id = stage_takeout(vault, {
        "box/open.md": b"# Open\n\nPlain words.\n", "box/shut.md": b"# Shut\n\nMarmalade.\n",
        export: json.dumps([claude_conversation(0)]).encode(),
        f"{ALBUM}/IMG_1.jpg": photo("IMG_1.jpg"), caption: sidecar("IMG_1.jpg", caption="Quay"),
    })
    stage = vault / "_Imports" / import_id
    if closed:
        _hide(vault, "excluded", f"_Imports/{import_id}/box/shut.md")
    with library_scope():
        assert export_expansion.find_exports(vault, import_id)
        (stage / export).unlink()
        while export_expansion.expand(vault, import_id, keep_going=lambda: True):
            pass
        (stage / caption).unlink()
        assert import_stage.read_expansion_state(vault, import_id)["exports"][export]["state"] == export_expansion.PARTIAL
        assert export_expansion.read(vault, import_id).partial == 1
        facts = export_sidecars.photo_facts(vault, import_id, {f"{ALBUM}/IMG_1.jpg"})
    assert "Quay" in json.dumps(facts), facts


def test_the_import_of_an_owner_ends_when_the_access_file_closes_an_export_that_it_registered(vault: Path) -> None:  # noqa: F811
    export = "chat/conversations.json"
    import_id = stage_takeout(vault, {
        "box/open.md": b"# Open\n\nPlain words.\n", export: json.dumps([claude_conversation(0)]).encode()})
    with library_scope():
        assert export_expansion.find_exports(vault, import_id)
    _hide(vault, "excluded", f"_Imports/{import_id}/{export}")
    asked = {"path": f"_Imports/{import_id}"}
    for _call_number in range(15):
        reply = _call(vault, None, "adoption_studio", action="file", response_detail="full", **asked)
        if reply.get("filing") != "working":
            break
        asked = {"continuation": reply["continuation"]}
    assert reply.get("filing") == "done" and reply["progress"]["remaining"] == 0, reply
    assert (vault / "_Imports" / import_id / export).is_file()


@pytest.mark.parametrize("recorded", (True, False))
@WAYS
def test_a_folder_whose_every_file_is_hidden_is_not_there_for_a_restricted_caller(way: str, recorded: bool, vault: Path) -> None:  # noqa: F811
    """A rule on `Folder/**` hides the files and says nothing of the folder, which then changed the name of the collection."""
    members = {"Journal/open.md": b"# Open\n\nPlain words.\n", "Marmalade/deep/shut.md": b"# Shut\n\nMore words.\n"}
    if recorded:
        import_id = stage_takeout(vault, members)
    else:
        import_id = str(uuid.uuid4())
        for name, data in members.items():
            (vault / "_Imports" / import_id / name).parent.mkdir(parents=True)
            (vault / "_Imports" / import_id / name).write_bytes(data)
    stage = f"_Imports/{import_id}"
    _hide(vault, way, f"{stage}/Marmalade/**" if way == "rule" else f"{stage}/Marmalade/deep/shut.md")

    def root(who: RequestPrincipal | None) -> str:
        with library_scope() if who is None else request_scope(who):
            record = import_stage.read(vault, import_id) if recorded else None
            assert (record is not None) is recorded
            return adoption_run._collection_of(vault, stage, None, record)["root"]

    assert root(GUEST) == f"{stage}/Journal"
    if way == "rule":
        assert root(None) == stage


@WAYS
def test_a_restricted_caller_neither_reads_nor_clears_the_record_of_a_discarded_window(way: str, vault: Path) -> None:  # noqa: F811
    """The reply to a guessed path would confirm it, and the owner would lose the note of a file that nobody filed."""
    shut = "box/shut.md"
    import_id = stage_takeout(vault, {"box/open.md": b"# Open\n\nPlain words.\n", shut: b"# Shut\n\nMarmalade.\n"})
    _hide(vault, way, f"_Imports/{import_id}/{shut}")
    cloud_import_job.discard(vault, import_id)

    said = set()
    for window, paths in ((import_id, [shut]), (import_id, ["box/open.md"]), (import_id, ["box/none.md"]), (str(uuid.uuid4()), [shut]), (None, None)):
        with request_scope(GUEST), pytest.raises(adoption_run.AdoptionRunError) as refused:
            import_windows.acknowledge(vault, window, paths)
        said.add((refused.value.code, refused.value.reason))
    assert len(said) == 1

    with request_scope(GUEST):
        (entry,) = import_windows.report(vault)["import_windows"]["windows"]
    assert entry["state"] == "discarded" and entry["members"] == []
    assert "unknown" in entry["residual"] and "unknown" in entry["acknowledged"]
    with library_scope():
        (entry,) = import_windows.report(vault)["import_windows"]["windows"]
        assert entry["residual"]["count"] == 2 and sorted(member["path"] for member in entry["members"]) == ["box/open.md", shut]
        assert import_windows.acknowledge(vault, import_id, [shut])["cleared"] == [shut]


@WAYS
def test_a_pending_rename_shows_only_with_the_staged_file_that_it_came_from(way: str, vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import_id = _job_stage(vault, {"scan.bin": PDF})
    _stop_after_the_rename_of(vault, monkeypatch, import_id)
    with pytest.raises(ArchiveRefused):
        cloud_import_job.discard(vault, import_id)
    renamed = ("Knowledge Base/Sources/Imported/2026-10-27-scan.bin",)

    def pending(who: RequestPrincipal | None) -> tuple[str, ...]:
        with library_scope() if who is None else request_scope(who):
            (window,) = import_windows.census(vault)
            return window.renames_pending

    _hide(vault, way, "Notes/Nowhere/**")
    assert pending(GUEST) == renamed
    _hide(vault, way, f"_Imports/{import_id}/Field Notes/scan.bin")
    assert pending(GUEST) == ()
    assert pending(None) == renamed


def test_the_filing_view_gives_a_restricted_caller_the_state_and_no_figure(vault: Path) -> None:  # noqa: F811
    """The record counts every file of the stage, the set-aside items of a hidden export too."""
    import_id = stage_takeout(vault, {"box/open.md": b"# Open\n\nPlain words.\n", "box/shut.xyz": b"zzz"})
    _hide(vault, "rule", f"_Imports/{import_id}/box/shut.xyz")
    whole = file_to_done(vault, import_id)
    with request_scope(GUEST):
        seen = import_filing.read_view(vault, import_id)
    assert whole["state"] == seen["state"] == "done" and whole["progress"]["total"] == 2
    assert not any(seen[key] for key in ("progress", "stop", "needs", "person")) and set(seen) <= {
        "state", "as_of", "progress", "stop", "needs", "person", "note"}


def test_a_restricted_caller_records_no_count_of_an_import(vault: Path) -> None:  # noqa: F811
    """The record is for every reader, and the counts of a view that leaves files out would tell the owner of fewer files."""
    import_id = stage_takeout(vault, {"box/open.md": b"# Open\n\nPlain words.\n", "box/shut.md": b"# Shut\n\nMarmalade.\n"})
    _hide(vault, "rule", f"_Imports/{import_id}/box/shut.md")
    reply = {"filing": "working", "progress": {"filed": 1, "skipped_duplicates": 0, "failed": 0}}
    recorded = []
    import_filing.start(vault)
    try:
        for who in (GUEST, None):
            with library_scope() if who is None else request_scope(who):
                with import_filing.agent_filing(vault, f"_Imports/{import_id}") as filing:
                    filing.returned(reply)
            recorded.append(((import_filing.read_record(vault, import_id) or {}).get("progress") or {}).get("filed"))
    finally:
        import_filing.stop(vault)
    assert recorded == [None, 1]


def test_the_note_of_a_kept_upload_never_says_that_the_whole_folder_can_go() -> None:
    """No record says which files the import left out, so the person looks for each file before a copy goes."""
    text = import_upload.unrecorded_note("_Imports/drop")["text"]
    assert "Never delete them yourself" in text and "delete a copy only when its file is in the vault" in text

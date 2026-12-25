"""A staged import lists and copies only what its caller may see, and nobody hears that a file is gone when it is only hidden."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from conftest import FIXTURE_VAULT, initialize_vault_state_offline
from test_adoption_consume import _adopt, _finish
from test_app_export_import import _private_journal_folder as _private_journal_folder
from test_app_export_import import vault as vault
from test_derived_identifier_egress import KB, RULE_ID, SCOPE_ID, _reset
from test_kept_speech_adoption import _stage, _transcribed
from test_kept_speech_adoption import long_transcripts as long_transcripts
from test_kept_speech_adoption import owner as owner
from test_takeout_sidecars import stage_takeout

from evermatter import (
    adoption_run,
    cloud_import_job,
    import_stage,
    import_windows,
    kept_speech,
)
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

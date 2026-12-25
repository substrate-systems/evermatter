"""A staged import reads, derives and copies only what its caller may see.

A stage can hold more than plain files: a chat export that becomes transcripts, a sidecar whose caption goes into the page
of its photo, and a recording that brings its transcript. Each is asked in a stage with the hidden file and in one without.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
from conftest import FIXTURE_VAULT, initialize_vault_state_offline
from test_app_export_import import _private_journal_folder as _private_journal_folder
from test_app_export_import import claude_conversation
from test_app_export_import import vault as vault
from test_derived_identifier_egress import KB, RULE_ID, SCOPE_ID, _reset
from test_kept_speech_adoption import STAGE, _stage, _transcribed
from test_kept_speech_adoption import owner as owner
from test_takeout_sidecars import ALBUM, photo, sidecar, stage_takeout

from evermatter import adoption_run, export_expansion, export_sidecars, import_stage, import_windows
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
        assert sorted(path for path, _size in import_stage.seen_files(vault, import_id)) == [f"{ALBUM}/IMG_1.jpg", "box/open.md"]
        while export_expansion.expand(vault, import_id, keep_going=lambda: True):
            pass
        assert export_sidecars.photo_facts(vault, import_id, {f"{ALBUM}/IMG_1.jpg"}) == {}
        listed = [member["path"] for window in import_windows.census(vault) for member in window.members]
        scanned = [row["path"] for row in adoption_run.walk_inventory(vault, path=f"_Imports/{import_id}")[0]]
    assert not {export, caption, plan} & set(listed)
    assert sorted(scanned) == [f"_Imports/{import_id}/{name}" for name in (f"{ALBUM}/IMG_1.jpg", "box/open.md")]
    derived = [path for path, _size in import_stage.staged_files(vault, import_id) if path not in members]
    assert derived == [], "the export made transcripts for a caller who may not see it"


@pytest.mark.parametrize("hidden_when", ("before the plan", "after the plan"))
@WAYS
def test_a_recording_brings_no_transcript_that_its_caller_may_not_see(
    way: str, hidden_when: str, owner: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", "1")
    binary, page = _transcribed(owner, monkeypatch, "talk.m4a")
    vault = tmp_path / "vault"  # noqa: F811
    shutil.copytree(FIXTURE_VAULT, vault)
    initialize_vault_state_offline(vault, source="import by view")
    staged = _stage(vault, binary, page)
    with library_scope():
        run = adoption_run.start(vault, path=STAGE)["run_id"]
        adoption_run.select(vault, run_id=run, include=[STAGE])
    if hidden_when == "before the plan":
        _hide(vault, way, staged["page"])
    with request_scope(GUEST):
        planned = adoption_run.plan(vault, run_id=run)
    if hidden_when == "after the plan":
        _hide(vault, way, staged["page"])
    with request_scope(GUEST):
        try:
            adoption_run.apply(vault, run_id=run, plan_id=planned["plan"]["plan_id"])
        except ValueError as refused:
            assert re.search("re-scan|stale|changed", str(refused))
    copies = [path.read_text(encoding="utf-8") for path in (vault / KB / "Sources").rglob("*.md")]
    assert not any("Line 1 of the talk" in copy for copy in copies)

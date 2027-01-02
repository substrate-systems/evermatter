"""A source is saved at the first call; a kind that nobody named stays open and visible.

The defects this binds: a capture with no kind, or with `other`, landed unseen in
`Sources/Other`; and a capture refused for its missing kind was sent twice or lost. Now:

- a capture with no kind, or with `other` or `unclassified`, is saved as `unclassified`,
  and its reply asks for the kind with one call on the saved page;
- every later capture reports the vault's unclassified sources as debt;
- a legacy `Sources/Other` page stays readable, findable and filterable.

Every fixture here is synthetic.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
import shutil
from pathlib import Path

import pytest
import yaml
from test_connector_boundary import configured_boundary as configured_boundary
from test_connector_boundary import sources_inbox_writer as sources_inbox_writer

from evermatter import add as add_module
from evermatter import adopt as adopt_module
from evermatter import commands, mutation_terminal
from evermatter import schema as schema_module
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.governance.principal import library_scope
from evermatter.tui.backend import EvermatterBackend

KB = "Knowledge Base"


def _vault_files(vault: Path) -> dict[str, bytes]:
    return {
        path.relative_to(vault).as_posix(): path.read_bytes()
        for path in sorted(vault.rglob("*"))
        if path.is_file()
    }


def _frontmatter(vault: Path, rel_path: str) -> dict:
    text = (vault / rel_path).read_text(encoding="utf-8")
    front, _, _ = text.partition("\n---\n")
    return yaml.safe_load(front.removeprefix("---\n"))


def _committed_envelope(leaf: object) -> dict:
    """The compact envelope an MCP/REST/CLI caller actually receives."""
    terminal = mutation_terminal.committed_terminal(
        leaf, request_id="r", receipt_id=None, idempotency_key=None
    )
    return mutation_terminal.project_terminal(terminal, "compact", outcome_verb="saved")


# ---------------------------------------------------------------------------
# A capture without a kind is saved, and its reply asks for the kind
# ---------------------------------------------------------------------------
def _settle(vault: Path, step: str, kind: str) -> dict:
    """Send the one call that `step` names, with `kind` for the material."""
    text = step[step.index("manage_memory_file("):]
    path = re.search(r"path='([^']+)'", text).group(1)
    assert "operation='reclassify'" in text and path in step
    return commands.op_manage_memory_file(
        vault, operation="reclassify", path=path, source_kind=kind, reason="read the content",
    )


@pytest.mark.parametrize("unchosen", [None, "other", "unclassified"])
def test_a_capture_without_a_chosen_kind_is_saved_and_its_reply_asks_for_the_kind(
    vault: Path, source_schema: schema_module.SourceSchema, unchosen: str | None
) -> None:
    with library_scope():
        out = commands.op_capture_source(
            vault, source_schema, content="Raw notes from a call.", title="Loose capture", source_kind=unchosen,
        )
        reply = _committed_envelope(out)

    path = out["source"]["path"]
    assert path.startswith(f"{KB}/Sources/Unclassified/")
    assert _frontmatter(vault, path)["source_type"] == "unclassified"
    assert "its kind is still open" in reply["user_summary"]
    step = reply["next_action"]
    assert path in step and "do not save again" in step
    # The reply itself asks, so no count of other open sources rides beside it.
    assert "structure_suggestion" not in reply

    settled = _settle(vault, step, "field-notebook")
    moved = settled["path"]
    assert moved.startswith(f"{KB}/Sources/Field Notebook/")
    assert _frontmatter(vault, moved)["source_type"] == "field-notebook"
    assert "Raw notes from a call." in (vault / moved).read_text(encoding="utf-8")
    assert not (vault / path).exists()


def test_owner_connector_capture_debt_ignores_hidden_sources_and_each_can_settle_its_own(
    sources_inbox_writer, vault: Path, tmp_path: Path,
) -> None:
    """A limited owner can capture publicly without learning another connector's source debt."""
    from evermatter import state_migration
    from evermatter.governance import principal, raw_protection

    _, authenticate = sources_inbox_writer
    clients = {name: authenticate(name) for name in ("limited", "full")}
    assert all(raw_protection.is_owner(who) for who in clients.values())
    assert clients["limited"].audience_id == clients["full"].audience_id

    hidden = tmp_path / "hidden-twin"
    shutil.copytree(vault, hidden)
    for folder, kind in (("Articles", "article"), ("Other", "other")):
        target = hidden / KB / "Sources" / folder / "private-source.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            f"---\ntype: source\nsource_type: {kind}\nproject: private-project\n"
            "title: Private source\n---\n\nPrivate source canary.\n",
        )

    advisories = {name: [] for name in clients}
    for root in (vault, hidden):
        authority = state_migration.assert_offline_migration_authority(source="isolated source-kind twin")
        state_migration.arm_connector_boundary_offline(root, authority=authority)
        source_schema = schema_module.load_source_schema(root)
        for name, who in clients.items():
            content = f"Public meeting notes captured by the {name} connector."
            with principal.request_scope(who):
                leaf = commands.op_capture_source(
                    root, source_schema, title=f"Public {name} session", content=content,
                    source_kind="session",
                )
                terminal = _committed_envelope(leaf)
            path = leaf["source"]["path"]
            # The limited connector's capture lands in its inbox; the unrestricted owner's in Sources.
            assert path.startswith(f"{KB}/Sources/{'Inbox/limited/' if name == 'limited' else ''}Sessions/")
            assert _frontmatter(root, path)["source_type"] == "session"
            assert content in (root / path).read_text()
            advisories[name].append(terminal.get("structure_suggestion"))

        # Each connector saves without a kind and can follow the step that its own reply names.
        for name, who in clients.items():
            with principal.request_scope(who):
                loose = commands.op_capture_source(
                    root, source_schema, title=f"Loose {name} notes", content=f"Loose notes of the {name} connector.",
                )
                assert _frontmatter(root, loose["source"]["path"])["source_type"] == "unclassified"
                settled = _settle(root, loose["next_action"], "session")
            assert _frontmatter(root, settled["path"])["source_type"] == "session"
            # The limited connector's source stays in its inbox, where its capture went.
            assert settled["path"].startswith(f"{KB}/Sources/{'Inbox/limited/' if name == 'limited' else ''}Sessions/")

    assert advisories["full"][0] is None
    assert advisories["full"][1]["kind"] == "source_classification_debt"
    assert advisories["full"][1]["unclassified_sources"] == 1
    assert advisories["full"][1]["folders"] == ["Other"]
    assert advisories["limited"] == [None, None]


def test_a_named_kind_adds_nothing_to_the_reply(vault: Path, source_schema) -> None:
    out = commands.op_capture_source(
        vault, source_schema, content="Raw notes.", title="Named capture", source_kind="article-notes",
    )

    assert "kind_open" not in out
    assert "still open" not in _committed_envelope(out)["user_summary"]


def test_an_add_without_a_kind_is_saved_with_the_same_statement(vault: Path, source_schema) -> None:
    out = commands.op_add(vault, source_schema, content="The terms.", title="Pasted terms")

    assert _frontmatter(vault, out["path"])["source_type"] == "unclassified"
    assert "still open" in out["kind_open"] and out["path"] in out["next_action"]


@pytest.mark.usefixtures("duplicate_index")
def test_a_text_sent_again_with_its_kind_gets_the_call_that_sets_it(vault: Path, source_schema) -> None:
    """The text is already there, so the second save changes nothing: the step carries the kind it named."""
    call = {"content": "Raw notes from a call.", "title": "Loose capture"}
    with library_scope():
        first = commands.op_capture_source(vault, source_schema, **call)
        again = commands.op_capture_source(vault, source_schema, **call, source_kind="session")
        third = commands.op_capture_source(vault, source_schema, **call)

    assert again["mutated"] is False
    assert again["source"]["path"] == first["source"]["path"]
    assert "source_kind='session'" in again["next_action"]
    # Without a kind the second save differs from the first in nothing.
    assert third["mutated"] is False and third["fields_not_applied"] == []
    assert "source_kind='<what it is>'" in third["next_action"]


def test_a_correction_keeps_an_open_kind_open_and_still_asks(vault: Path, source_schema) -> None:
    first = commands.op_capture_source(vault, source_schema, content="Raw notes.", title="Loose capture")
    fixed = commands.op_capture_source(
        vault, source_schema, content="Raw notes, corrected.", title="Loose capture",
        correction={
            "supersedes": first["source"]["path"], "reason": "one line was cut off",
            "expected_hash": vault_module.content_hash((vault / first["source"]["path"]).read_text(encoding="utf-8")),
        },
    )

    assert "still open" in fixed["kind_open"]
    assert fixed["source"]["path"] in fixed["next_action"]


def _label_a_kind(vault: Path) -> None:
    """Give the vault the kind `lab-report`, whose sources are health sources."""
    registry = vault / KB / "_Schema" / "source-taxonomy.yaml"
    front = yaml.safe_load(registry.read_text(encoding="utf-8")) if registry.exists() else {"version": 1}
    front.setdefault("source_kinds", {})["lab-report"] = {
        "description": "a laboratory result", "path_label": "Lab Reports", "sensitivity": ["health"],
    }
    registry.write_text(yaml.safe_dump(front), encoding="utf-8")


@pytest.mark.parametrize("unchosen", [None, "unclassified"])
def test_a_vault_whose_kinds_give_labels_asks_for_the_kind_first(vault: Path, source_schema, unchosen) -> None:
    """Defect: the source was saved with its kind open, so without the label that its kind gives."""
    _label_a_kind(vault)
    call = {"content": "Ferritin 80.", "title": "Panel"}
    before = _vault_files(vault)

    for save in (commands.op_capture_source, commands.op_add):
        with pytest.raises(OpError) as refused:
            save(vault, source_schema, **call, source_kind=unchosen)
        assert refused.value.code == "SOURCE_KIND_REQUIRED" and "source_kind" in refused.value.remediation
    early = commands._source_kind_refusal(vault, {**call, "source_kind": unchosen})
    assert early is not None and early.code == "SOURCE_KIND_REQUIRED"
    assert commands._source_kind_refusal(vault, {**call, "source_kind": "lab-report"}) is None
    assert _vault_files(vault) == before

    named = commands.op_capture_source(vault, source_schema, **call, source_kind="lab-report")
    assert _frontmatter(vault, named["source"]["path"])["sensitivity"] == ["health"]
    own = commands.op_capture_source(
        vault, source_schema, content="Creatinine 90.", title="Second panel", sensitivity=["health"])
    assert _frontmatter(vault, own["source"]["path"])["source_type"] == "unclassified"


def test_a_source_that_gets_its_first_kind_takes_that_kinds_sensitivity(vault: Path, source_schema) -> None:
    """A capture that names the kind is labelled at once; naming it afterwards must not leave the page open."""
    out = commands.op_capture_source(vault, source_schema, content="Ferritin 80.", title="Panel")
    # An upload is stored without its kind also where kinds give labels, so the reply says there what the page lacks.
    said, page = "an open kind gives none", [out["source"]["path"]]
    assert said not in add_module.open_kind_reply(vault, page)[1]
    _label_a_kind(vault)
    assert said in add_module.open_kind_reply(vault, page)[1]

    settled = _settle(vault, out["next_action"], "lab-report")

    assert _frontmatter(vault, settled["path"])["sensitivity"] == ["health"]
    assert any("health" in warning for warning in settled["warnings"])


def test_a_file_without_a_kind_is_saved_and_its_reply_asks_for_the_kind(
    vault: Path, source_schema, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from test_write_intake import _fetch_figures

    fetched = _fetch_figures(monkeypatch, tmp_path)
    out = commands.op_capture_source(
        vault, source_schema, title="Attached manual",
        files=[{"download_url": "https://files.example/a", "file_id": "file-a"}],
    )

    assert fetched == ["file-a"]
    assert "still open" in out["kind_open"], out
    assert "Sources/Unclassified/" in out["next_action"]


def test_a_new_slug_registers_and_lands_in_its_projected_folder(
    vault: Path, source_schema: schema_module.SourceSchema
) -> None:
    out = commands.op_capture_source(
        vault, source_schema, content="Ridge counts, 06:10.", title="Ridge survey",
        source_kind="field-notebook",
    )

    assert out["source"]["path"].startswith(f"{KB}/Sources/Field Notebook/")
    registry = yaml.safe_load(
        (vault / KB / "_Schema" / "source-taxonomy.yaml").read_text(encoding="utf-8")
    )
    assert "field-notebook" in registry["source_kinds"]


def test_a_url_refusal_names_what_to_capture_instead(
    vault: Path, source_schema: schema_module.SourceSchema
) -> None:
    """A transcript held without its URL must not be pushed into a catch-all."""
    with pytest.raises(ValueError, match="INVALID_SOURCE") as refused:
        commands.op_capture_source(
            vault, source_schema, content="Speaker: welcome to the talk.",
            title="Conference talk", source_kind="video",
        )

    reason = str(refused.value)
    assert "url" in reason
    assert "source_kind" in reason, "the refusal must name the other way forward"
    # Following that guidance succeeds without a URL.
    out = commands.op_capture_source(
        vault, source_schema, content="Speaker: welcome to the talk.",
        title="Conference talk", source_kind="transcript",
    )
    assert out["source"]["path"]


# ---------------------------------------------------------------------------
# Every way in: recorded as unclassified, reported as debt
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("labels", [False, True])
def test_the_terminal_ui_records_a_kindless_thought_as_unclassified(vault: Path, labels: bool) -> None:
    """Its screens have no field for a kind, so a vault whose kinds give labels must not ask there."""
    if labels:
        _label_a_kind(vault)
    backend = EvermatterBackend(str(vault))
    assert backend.resolve_vault().initialized

    result = backend.capture_thought("Call the plumber about the valve.", "Plumber")

    path = result["path"]
    assert path.startswith(f"{KB}/Sources/Unclassified/")
    assert _frontmatter(vault, path)["source_type"] == "unclassified"


def test_a_kindless_out_of_band_upload_is_recorded_as_unclassified(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person may post these bytes from the upload form, with no agent to ask."""
    from starlette.testclient import TestClient

    from evermatter import server, upload_tokens

    secret = "upload-secret"
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "leases"))
    monkeypatch.setenv("EVERMATTER_UPLOAD_TOKEN", secret)
    monkeypatch.setenv("EVERMATTER_DISABLE_RELEVANCE_CHECK", "1")
    monkeypatch.setenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", "1")
    client = TestClient(server.build_server(require_auth=False).http_app())
    token = upload_tokens.mint(secret, scope=upload_tokens.upload_scope("source"))

    response = client.post(
        "/upload",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("scan.txt", b"Warranty card, serial 4471.", "text/plain")},
        data={"title": "Warranty card"},
    )

    assert response.status_code in (200, 201), response.text
    page = response.json()["path"]
    assert page.startswith(f"{KB}/Sources/Unclassified/")
    assert _frontmatter(vault, page)["source_type"] == "unclassified"


def test_unclassified_sources_are_reported_as_debt_on_the_next_agent_capture(
    vault: Path, source_schema: schema_module.SourceSchema
) -> None:
    EvermatterBackend(str(vault)).capture_thought(
        "Buy filters for the furnace.", "Furnace filters"
    )

    with library_scope():
        leaf = commands.op_capture_source(
            vault, source_schema, content="Ridge counts, 06:10.", title="Ridge survey",
            source_kind="field-notebook",
        )

    advisory = _committed_envelope(leaf)["structure_suggestion"]
    assert advisory["kind"] == "source_classification_debt"
    assert advisory["unclassified_sources"] == 1
    assert advisory["folders"] == ["Unclassified"]


def test_a_legacy_vault_import_is_unclassified_and_counts_as_debt(
    vault: Path, source_schema: schema_module.SourceSchema
) -> None:
    legacy = vault / "Legacy" / "boiler-receipt.md"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("# Boiler receipt\n\nPaid in full.\n", encoding="utf-8")

    report = adopt_module.adopt(
        vault, mode="copy-as-sources", selected_paths=["Legacy/boiler-receipt.md"],
        today=dt.date(2026, 10, 7),
    )
    imported = report["copy"]["copied_sources"][0]["source_path"]
    assert _frontmatter(vault, imported)["source_type"] == "unclassified"

    with library_scope():
        leaf = commands.op_capture_source(
            vault, source_schema, content="Ridge counts, 06:10.", title="Ridge survey",
            source_kind="field-notebook",
        )
    advisory = leaf["source"]["structure_suggestion"]
    assert advisory["unclassified_sources"] == 1
    assert advisory["folders"] == ["Imported"]


# ---------------------------------------------------------------------------
# Legacy Sources/Other stays readable, findable and filterable
# ---------------------------------------------------------------------------
def _legacy_other_page(vault: Path) -> str:
    folder = vault / KB / "Sources" / "Other"
    folder.mkdir(parents=True)
    page = folder / "2026-01-05-harbour-ferry-timetable.md"
    page.write_text(
        "---\ntype: source\ntitle: Harbour ferry timetable\nsource_type: other\n"
        "captured: 2026-01-05\ntags: []\ningested_into: []\n---\n\n"
        "# Harbour ferry timetable\n\n## Capture\n\nThe harbour ferry leaves at 07:40.\n",
        encoding="utf-8",
    )
    return page.relative_to(vault).as_posix()


def test_a_legacy_other_page_stays_readable_findable_and_filterable(
    vault: Path,
) -> None:
    rel = _legacy_other_page(vault)

    read = commands.op_read_memory(vault, path=rel)
    assert "07:40" in str(read)

    found = commands.op_ask_memory(vault, query="harbour ferry timetable", limit=10)
    assert rel.removesuffix(".md") in str(found)

    filtered = commands.op_ask_memory(
        vault, query="harbour ferry timetable", source_kinds=["other"], limit=10
    )
    assert rel.removesuffix(".md") in str(filtered)


def test_a_legacy_other_page_counts_as_debt(
    vault: Path, source_schema: schema_module.SourceSchema
) -> None:
    _legacy_other_page(vault)

    with library_scope():
        leaf = commands.op_capture_source(
            vault, source_schema, content="Ridge counts, 06:10.", title="Ridge survey",
            source_kind="field-notebook",
        )

    advisory = leaf["source"]["structure_suggestion"]
    assert advisory["unclassified_sources"] == 1
    assert advisory["folders"] == ["Other"]


def test_a_restricted_caller_gets_no_debt_count(
    sources_inbox_writer, vault: Path, source_schema: schema_module.SourceSchema
) -> None:
    """The debt count covers pages a restricted caller may not see, so it gets none."""
    from evermatter import state_migration
    from evermatter.governance.principal import request_scope

    _, authenticate = sources_inbox_writer
    _legacy_other_page(vault)
    authority = state_migration.assert_offline_migration_authority(source="isolated debt-count stop window")
    state_migration.arm_connector_boundary_offline(vault, authority=authority)
    # A bound non-owner: the limited client's binding under another audience.
    non_owner = dataclasses.replace(authenticate("limited"), audience_id="principal:" + "ab" * 32)

    with request_scope(non_owner):
        leaf = commands.op_capture_source(
            vault, source_schema, content="Ridge counts, 06:10.", title="Ridge survey",
            source_kind="session",
        )

    assert leaf["source"]["path"].startswith(f"{KB}/Sources/Inbox/limited/Sessions/")
    assert "structure_suggestion" not in leaf["source"]


def test_hosted_nonowner_gets_no_debt_advisory(vault: Path, source_schema) -> None:
    from evermatter.governance.principal import request_scope, resolve_rest_principal

    _legacy_other_page(vault)
    with request_scope(resolve_rest_principal("tenant-capture")):
        leaf = commands.op_capture_source(
            vault, source_schema, title="Field report", content="Three nests.",
            source_kind="field-notebook",
        )

    assert "structure_suggestion" not in leaf["source"]


def test_incomplete_debt_scan_does_not_change_a_committed_capture(
    vault: Path, source_schema, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    _legacy_other_page(vault)
    scandir = os.scandir

    def unreadable(path):
        if Path(path) == vault / KB / "Sources" / "Other":
            raise PermissionError("synthetic unreadable debt folder")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", unreadable)
    with library_scope():
        leaf = commands.op_capture_source(
            vault, source_schema, title="Field report", content="Three nests.",
            source_kind="field-notebook",
        )

    assert (vault / leaf["source"]["path"]).is_file()
    assert "structure_suggestion" not in leaf["source"]

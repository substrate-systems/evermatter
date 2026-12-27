"""The registry-driven product CLI operations (`ask_memory`/`read_memory`/`remember` …).

Drives `evermatter.__main__.main` in-process with explicit argv against a temp vault,
asserting the human vs `--json` envelope output and the 0/1/2 exit-code contract.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import sys
import unicodedata
from pathlib import Path

import pytest
import yaml

from evermatter import (
    commands,
    entity_registry,
    find,
    freshness,
    lexstore,
    media_jobs,
    review_state,
    semantic_index,
    writer_lease,
)
from evermatter.__main__ import main

_INSIGHT = "Knowledge Base/Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"


@pytest.fixture(autouse=True)
def _isolated_writer_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease-state"))
    writer_lease.reset_managers_for_tests()
    yield
    writer_lease.reset_managers_for_tests()


def _run(argv: list[str], capsys) -> tuple[int, str, str]:
    try:
        code = main(argv)
    except SystemExit as e:  # argparse usage errors
        code = e.code if isinstance(e.code, int) else 1
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_ask_memory_json_envelope(vault: Path, capsys) -> None:
    code, out, _ = _run(["ask_memory", "metabolism", "--mode", "keyword", "--json"], capsys)
    assert code == 0
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    # The fixture vault holds uncompiled Sources, so the session's first recall carries the
    # due-state block and the hits arrive in the envelope.
    hits = payload["data"]["hits"]
    assert isinstance(hits, list)
    assert hits, "keyword ask_memory for 'metabolism' should surface fixture notes"


def test_ask_memory_human_output(vault: Path, capsys) -> None:
    code, out, _ = _run(["ask_memory", "metabolism", "--mode", "keyword"], capsys)
    assert code == 0
    assert ".md" in out
    assert '"success"' not in out


def test_ask_cli_lists_hits_and_summarises_referents_for_cue_queries(
    vault: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rel = "Knowledge Base/Entities/People/aster-vale.md"
    target = vault / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "---\n"
        "type: entity\n"
        "title: Aster Vale\n"
        "entity_type: person\n"
        "status: active\n"
        "updated: 2026-08-01\n"
        "---\n\n"
        "# Aster Vale\n\nA synthetic person used for CLI recall.\n",
        encoding="utf-8",
    )
    entries = [(str(path), freshness.stat_signature(path)) for path in vault.rglob("*.md")]
    freshness.seed(vault, "kb", entries)
    freshness.seed(vault, "vault", entries)
    lexstore.ensure_fresh(vault)
    find.clear_cache()
    entity_registry.clear_entity_registry_cache()
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")

    code, out, err = _run(
        [
            "ask_memory",
            "which person was Aster Vale",
            "--mode",
            "hybrid",
            "--no-rerank",
        ],
        capsys,
    )

    assert code == 0, err
    assert rel in out
    assert "referents: resolved; resolved: Aster Vale; unresolved: 0" in out
    assert not out.lstrip().startswith("{")


def test_ask_memory_cli_preserves_explanation_envelope(vault: Path, capsys) -> None:
    code, out, err = _run(
        [
            "ask_memory",
            "metabolism",
            "--mode",
            "keyword",
            "--explain",
            "--json",
        ],
        capsys,
    )
    assert code == 0, err
    data = json.loads(out.strip().splitlines()[-1])["data"]
    assert data["retrieval_profile"]["effective_mode"] == "keyword"
    assert data["hits"][0]["ranking_explanation"]["final_rank"] == 1


def test_ask_cli_explain_without_json_keeps_explanation_envelope_on_cue_queries(
    vault: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rel = "Knowledge Base/Entities/People/aster-vale.md"
    target = vault / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "---\n"
        "type: entity\n"
        "title: Aster Vale\n"
        "entity_type: person\n"
        "status: active\n"
        "updated: 2026-08-01\n"
        "---\n\n"
        "# Aster Vale\n\nA synthetic person used for explained CLI recall.\n",
        encoding="utf-8",
    )
    entries = [(str(path), freshness.stat_signature(path)) for path in vault.rglob("*.md")]
    freshness.seed(vault, "kb", entries)
    freshness.seed(vault, "vault", entries)
    lexstore.ensure_fresh(vault)
    find.clear_cache()
    entity_registry.clear_entity_registry_cache()
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")

    code, out, err = _run(
        [
            "ask_memory",
            "which person was Aster Vale",
            "--mode",
            "hybrid",
            "--no-rerank",
            "--explain",
        ],
        capsys,
    )

    assert code == 0, err
    data = json.loads(out)
    assert data["referents"]["resolved"][0]["path"] == rel
    assert data["retrieval_profile"]["effective_mode"] == "hybrid_lexical"
    assert data["hits"][0]["ranking_explanation"]["final_rank"] == 1


def test_ask_memory_semantic_unit_filters(vault: Path, capsys) -> None:
    rel = "Knowledge Base/Notes/Insights/cli-semantic-recall.md"
    (vault / rel).write_text(
        "---\n"
        "type: insight\n"
        "title: CLI semantic recall\n"
        "exomem_id: 9d17ec74-79e1-4cb2-9828-9b245166dc95\n"
        "status: active\n"
        "updated: 2026-07-16\n"
        "metadata:\n"
        "  priority: 7\n"
        "---\n\n"
        "## Decision\n"
        "- category: config\n"
        "- id: cli-semantic\n\n"
        "CLI semantic needle.\n",
        encoding="utf-8",
    )
    entries = [
        (str(path), freshness.stat_signature(path)) for path in vault.rglob("*.md")
    ]
    freshness.seed(vault, "kb", entries)
    freshness.seed(vault, "vault", entries)
    lexstore.ensure_fresh(vault)

    code, out, err = _run(
        [
            "ask_memory",
            "CLI semantic needle",
            "--mode",
            "keyword",
            "--scope",
            "kb-only",
            "--categories",
            "config",
            "--kinds",
            "decision",
            "--filters",
            '{"page.frontmatter:/metadata/priority":{"$eq":7}}',
            "--result-level",
            "unit",
            "--explain",
            "--json",
        ],
        capsys,
    )

    assert code == 0, err
    data = json.loads(out.strip().splitlines()[-1])["data"]
    assert [item["parent_path"] for item in data["hits"]] == [rel]
    assert data["hits"][0]["result_type"] == "semantic_unit"
    assert data["hits"][0]["ranking_explanation"]["final_rank"] == 1
    assert data["retrieval_profile"]["effective_result_level"] == "unit"


def test_read_memory_reads_a_page(vault: Path, capsys) -> None:
    code, out, _ = _run(
        [
            "read_memory",
            "Notes/Insights/progressive-disclosure-without-mode-fragmentation",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    assert payload["data"]["frontmatter"]["type"] == "insight"


def test_observe_memory_adds_and_returns_exact_unit(vault: Path, capsys) -> None:
    rel = "Knowledge Base/Notes/Insights/cli-observe.md"
    (vault / rel).write_text(
        "---\n"
        "type: insight\n"
        "exomem_id: 0cd1fa26-ad3f-4df0-bc82-e57d011b7ace\n"
        "title: CLI observe\n"
        "status: active\n"
        "updated: 2026-07-16\n"
        "---\n\n"
        "# CLI observe\n",
        encoding="utf-8",
    )

    code, out, err = _run(
        [
            "observe_memory",
            rel,
            "--operation",
            "add",
            "--category",
            "Config Rule",
            "--content",
            "CLI structured unit",
            "--tags",
            "cli",
            "--tags",
            "storage",
            "--response-detail",
            "full",
            "--json",
        ],
        capsys,
    )

    assert code == 0, f"{err}\n{out}"
    data = json.loads(out.strip().splitlines()[-1])["data"]["diagnostics"]
    assert data["unit"]["category_key"] == "config_rule"
    assert data["unit"]["tags"] == ["cli", "storage"]
    assert data["unit_ref"].endswith(data["unit"]["anchor"])


def test_read_memory_reads_exact_semantic_unit(vault: Path, capsys) -> None:
    rel = "Knowledge Base/Notes/Insights/cli-exact-unit.md"
    (vault / rel).write_text(
        "---\n"
        "type: insight\n"
        "exomem_id: 12345678-1234-5678-1234-567812345678\n"
        "title: CLI exact unit\n"
        "status: active\n"
        "updated: 2026-07-16\n"
        "---\n\n"
        "- [config] CLI can read this unit ^cli-unit\n",
        encoding="utf-8",
    )
    state = semantic_index.current_parent_index_state(vault, rel)
    unit_ref = state.document.units[0].unit_ref
    assert unit_ref is not None
    expected = commands.op_read_memory(vault, path=rel, unit_ref=unit_ref)

    code, out, _ = _run(
        ["read_memory", rel, "--unit-ref", unit_ref, "--json"],
        capsys,
    )

    assert code == 0
    data = json.loads(out.strip().splitlines()[-1])["data"]
    assert data == expected
    assert data["status"] == "found"
    assert data["unit"]["unit_ref"] == unit_ref
    assert data["unit"]["content"] == "CLI can read this unit"


def test_review_memory_attention_runs(vault: Path, capsys) -> None:
    code, out, _ = _run(["review_memory", "--mode", "attention", "--limit", "5", "--json"], capsys)
    assert code == 0
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    data = payload["data"]
    assert {"items", "summary", "shown", "total", "truncated", "upstream_truncated"} <= set(data)
    assert data["shown"] == len(data["items"]) <= 5
    code2, out2, _ = _run(
        ["review_memory", "--mode", "attention", "--categories", "stale_review", "--json"],
        capsys,
    )
    assert code2 == 0
    data2 = json.loads(out2.strip().splitlines()[-1])["data"]
    surfaced = {c for it in data2["items"] for c in it["categories"]}
    assert surfaced <= {"stale_review"}


def test_review_memory_activation_runs(vault: Path, capsys) -> None:
    code, out, _ = _run(
        ["review_memory", "--mode", "activation", "--limit", "3", "--json"],
        capsys,
    )

    assert code == 0
    data = json.loads(out.strip().splitlines()[-1])["data"]
    assert data["coverage"]["eligible_pages"] > 0
    assert data["shown"] == len(data["items"]) <= 3
    assert all(item["ref"].startswith("evermatter://review/") for item in data["items"])


def test_review_item_context_runs_from_cli(vault: Path, capsys) -> None:
    code, out, _ = _run(
        ["review_memory", "--mode", "activation", "--limit", "1", "--json"],
        capsys,
    )
    assert code == 0
    item = json.loads(out.strip().splitlines()[-1])["data"]["items"][0]

    code, out, _ = _run(
        [
            "review_item_context",
            item["ref"],
            "--expected-fingerprint",
            item["fingerprint"],
            "--max-body-chars",
            "200",
            "--json",
        ],
        capsys,
    )

    assert code == 0
    data = json.loads(out.strip().splitlines()[-1])["data"]
    assert data["item"]["ref"] == item["ref"]
    assert data["target"]["path"] == item["path"]


def test_review_memory_audit_runs(vault: Path, capsys) -> None:
    code, out, _ = _run(["review_memory", "--mode", "audit", "--json"], capsys)
    assert code == 0
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    assert "findings" in payload["data"]


def test_remember_write(vault: Path, capsys) -> None:
    code, out, _ = _run(
        [
            "remember",
            "--title",
            "CLI can write",
            "--content",
            "# CLI can write\n\n## Claim\n\nThe kb CLI writes notes.\n",
            "--field",
            "status=draft",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    written = vault / payload["data"]["path"]
    assert written.exists()
    assert "CLI can write" in written.read_text(encoding="utf-8")


def test_remember_validate_only_exposes_review_draft(vault: Path, capsys) -> None:
    code, out, err = _run(
        [
            "remember",
            "--title",
            "CLI review draft",
            "--slug",
            "cli-review-draft",
            "--content",
            "# CLI review draft\n\nA disconnected conclusion.\n",
            "--field",
            "suggestions=false",
            "--field",
            "validate_only=true",
            "--json",
        ],
        capsys,
    )

    assert code == 0, err
    data = json.loads(out.strip().splitlines()[-1])["data"]
    assert data["mutated"] is False
    assert data["draft_id"] and data["draft_hash"] and data["draft_token"]
    assert not (vault / data["destination"]).exists()


def test_remember_cli_validation_projects_experiment_vocabulary(vault: Path, capsys) -> None:
    code, out, err = _run(
        [
            "remember",
            "--title",
            "CLI canonical experiment",
            "--content",
            "# CLI canonical experiment\n\n## Hypothesis\n\nA bounded trial.\n",
            "--field",
            "note_type=experiment",
            "--field",
            "domain=Health",
            "--field",
            "started=2026-05-18",
            "--field",
            "duration=one day",
            "--field",
            "status=draft",
            "--field",
            "validate_only=true",
            "--json",
        ],
        capsys,
    )

    assert code == 0, err
    resolution = json.loads(out.strip().splitlines()[-1])["data"]["vocabulary_resolution"]
    assert resolution["requested"] == "Health"
    assert resolution["canonical"] == "health"


def test_remember_cli_carries_neighbour_domain_decision(vault: Path, capsys) -> None:
    fields = [
        "note_type=experiment",
        "domain=wealth",
        "started=2026-05-18",
        "duration=one day",
        "status=draft",
        "validate_only=true",
    ]
    base = [
        "remember",
        "--title",
        "CLI prepared experiment",
        "--content",
        "# CLI prepared experiment\n\n## Hypothesis\n\nA bounded trial.\n",
    ]
    prepared_argv = [*base, *(item for field in fields for item in ("--field", field)), "--json"]
    code, out, err = _run(prepared_argv, capsys)

    assert code == 0, err
    prepared = json.loads(out.strip().splitlines()[-1])["data"]
    assert prepared["mutated"] is False
    assert "destination" not in prepared

    decision = json.dumps(
        {
            "evidence_fingerprint": prepared["vocabulary_preparation"]["evidence_fingerprint"],
            "outcome": "create",
            "canonical": "wealth",
        }
    )
    decided_argv = [
        *base,
        *(item for field in [*fields, f"vocabulary_decision={decision}"] for item in ("--field", field)),
        "--json",
    ]
    code, out, err = _run(decided_argv, capsys)

    assert code == 0, err
    assert json.loads(out.strip().splitlines()[-1])["data"]["vocabulary_resolution"]["canonical"] == "wealth"


def test_remember_unicode_title_with_explicit_slug(vault: Path, capsys) -> None:
    code, out, err = _run(
        [
            "remember",
            "--title",
            "睡眠",
            "--slug",
            "sleep",
            "--content",
            "## 要約\n\n本文。\n",
            "--field",
            "status=draft",
            "--json",
        ],
        capsys,
    )
    assert code == 0, err
    data = json.loads(out.strip().splitlines()[-1])["data"]
    assert data["path"].endswith("/sleep.md")
    text = (vault / data["path"]).read_text(encoding="utf-8")
    frontmatter = text.removeprefix("---\n").split("\n---\n", 1)[0]
    assert yaml.safe_load(frontmatter)["title"] == "睡眠"


def test_remember_field_escape(vault: Path, capsys) -> None:
    code, out, _ = _run(
        [
            "remember",
            "--title",
            "Field escape works",
            "--content",
            "# Field escape works\n\n## Question\n\nq\n",
            "--field",
            "note_type=research-note",
            "--field",
            "project=project-alpha",
            "--field",
            "status=draft",
            "--json",
        ],
        capsys,
    )
    assert code == 0
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    assert "Project Alpha" in payload["data"]["path"]


@pytest.mark.parametrize("command_name", ["remember", "replace_memory"])
def test_field_escape_command_help_exposes_response_detail(
    command_name: str,
    capsys,
) -> None:
    code, out, err = _run([command_name, "--help"], capsys)

    assert code == 0, err
    assert "--response-detail" in out
    assert "{compact,full,legacy}" in out


@pytest.mark.parametrize(
    ("argv", "command_name"),
    [
        (
            ["remember", "--content", "# Remember\n", "--title", "Remember"],
            "remember",
        ),
        (
            [
                "replace_memory",
                "Knowledge Base/Notes/Insights/old.md",
                "--content",
                "# Replace\n",
                "--title",
                "Replace",
            ],
            "replace_memory",
        ),
    ],
)
def test_field_escape_commands_forward_response_detail_through_real_parser(
    vault: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    command_name: str,
) -> None:
    calls: list[tuple[str, dict]] = []

    def fake_invoke(command, *injected, **kwargs):  # noqa: ANN001, ARG001
        calls.append((command.name, kwargs))
        return {"ok": True, "status": "committed", "mutated": True, "paths": []}

    monkeypatch.setattr(writer_lease, "invoke_command", fake_invoke)

    code, out, err = _run([*argv, "--response-detail", "full", "--json"], capsys)

    assert code == 0, f"{err}\n{out}"
    assert len(calls) == 1
    assert calls[0][0] == command_name
    assert calls[0][1]["response_detail"] == "full"


def test_adopt_human_renderer_prints_compact_terminal_decisively(capsys) -> None:
    from evermatter.__main__ import _print_human

    _print_human(
        {
            "user_summary": "Saved the adoption manifest.",
            "path": "Knowledge Base/_Adoption/manifest.md",
        },
        op="adopt_vault",
    )
    out = capsys.readouterr().out

    assert '"user_summary": "Saved the adoption manifest."' in out
    assert "Adoption report" not in out
    assert "Mode: scan-only" not in out


def test_adopt_human_renderer_reads_the_leaf_of_a_reply_that_acknowledges_derived_rows(capsys) -> None:
    """A committed adoption whose reply acknowledges its derived rows, as a store-mode write does:
    the leaf sits under ``leaf_result``, and a renderer that took ``diagnostics`` as the leaf prints
    an empty scan-only report."""
    from evermatter.__main__ import _print_human

    _print_human(
        {
            "user_summary": "Adopted 2 files.",
            "diagnostics": {
                "operational": {"ok": True, "status": "committed", "mutated": True},
                "leaf_result": {"mode": "copy", "summary": {"totals": {"files": 2, "markdown": 2, "dirs": 1}}},
                "derived_components": [{"component": "lexstore", "state": "completed", "code": None}],
            },
        },
        op="adopt_vault",
    )
    out = capsys.readouterr().out

    assert "Mode: copy" in out
    assert "Scan: 2 files, 2 markdown, 1 folders" in out


#: A window title for the terminal, a colour, one byte that starts such a code, and a return to the line's start.
_CODED = "Plan\x1b]0;other\x07 \x1b[31mred \x9b2J \x7f\rend"
_SHOWN = "Plan ]0;other   [31mred  2J   end"


@pytest.mark.parametrize(
    ("result", "op"),
    [
        ([{"path": f"{_CODED}.md", "title": _CODED}], None),
        ({"path": _CODED, "text": "a\tb"}, None),
        ({"hits": [{"path": "a.md", "title": _CODED}], "referents": {"resolved": [{"title": _CODED}]}}, None),
        ({"user_summary": "Found 1.", "hits": [{"path": "a.md", "title": _CODED}], "notice": _CODED}, None),
        ({"items": [{"path": _CODED, "title": _CODED, "key": _CODED, "state": _CODED}]}, "review_memory"),
    ],
)
def test_a_command_prints_plain_text_for_a_person(result, op, capsys) -> None:
    from evermatter.__main__ import _print_human

    _print_human(result, op=op)
    out = capsys.readouterr().out

    assert "end" in out
    assert [char for char in out if char != "\n" and unicodedata.category(char) == "Cc"] == []


def test_plain_text_keeps_every_other_character(capsys) -> None:
    from evermatter.__main__ import _print_human

    _print_human([{"path": "Notes/Über.md", "title": f"{_CODED} 東京 \N{PARTY POPPER}"}])

    assert capsys.readouterr().out == f"Notes/Über.md  {_SHOWN} 東京 \N{PARTY POPPER}\n"


#: A saved text that would add a line of its own to a list, and move the rest of it to the next column.
_BROKEN = "Plan\n2. [HIGH] other\tend"


@pytest.mark.parametrize(
    ("result", "op", "lines"),
    [
        ([{"path": f"{_BROKEN}.md", "title": _BROKEN}], None, 1),
        ({"user_summary": "Found 1.", "hits": [{"path": "a.md", "title": _BROKEN}], "notice": _BROKEN}, None, 2),
        ({"hits": [{"path": "a.md", "title": _BROKEN}], "referents": {"resolved": [{"title": _BROKEN}]}}, None, 2),
        ({"path": _BROKEN, "ref": "r", "state": "updated"}, "triage_memory", 3),
    ],
)
def test_a_saved_text_stays_on_its_line_for_a_person(result, op, lines, capsys) -> None:
    from evermatter.__main__ import _print_human

    _print_human(result, op=op)
    out = capsys.readouterr().out

    assert "Plan 2. [HIGH] other end" in out
    assert len(out.splitlines()) == lines and "\t" not in out


@pytest.mark.parametrize("as_json", (False, True), ids=("text", "json"))
def test_a_finding_of_the_backup_keeps_its_path_on_one_line(as_json, monkeypatch, tmp_path: Path, capsys) -> None:
    from evermatter import vault_backup, vault_backup_cli

    outcome = {"state": "ok", "at": None}
    block = {
        "state": vault_backup.CONFIGURED, "repository_id": "r", "include_originals": True, "keep": {},
        "last_backup": outcome, "last_retention": outcome, "last_check": outcome, "last_sampled_restore": outcome,
        "next_due": dict.fromkeys(("backup", "check", "sampled_restore")), "last_error": None,
        "findings": [{"activity": "sample", "path": _BROKEN, "code": "C"}],
    }
    monkeypatch.setattr(vault_backup_cli, "_vault", lambda _raw: tmp_path)
    monkeypatch.setattr(vault_backup, "status", lambda *_args, **_more: block)

    assert vault_backup_cli.main(["status", *(["--json"] if as_json else [])]) == 0
    out = capsys.readouterr().out
    if as_json:
        assert json.loads(out)["findings"][0]["path"] == _BROKEN
    else:
        assert [line for line in out.splitlines() if "Plan" in line or "other" in line] == [
            "  finding: sample  Plan 2. [HIGH] other end C"]


def test_the_proposal_of_access_rules_keeps_a_folder_name_on_its_line() -> None:
    from evermatter import personalize

    lines: list[str] = []
    proposal = personalize.FolderProposal(
        folder=_BROKEN, classification=personalize.CLASS_READONLY, reason="r", files=1, markdown=1, binary=0, junk=0,
        already_configured=None)
    report = personalize.PersonalizeReport(
        vault="v", access_path="_access.yaml", proposals=(proposal,), add_readonly=(_BROKEN,), add_excluded=(),
        wrote=False, cap_omitted=0)
    personalize._render_proposals(report, lines.append)

    assert lines == [f"  Plan 2. [HIGH] other end/  -> {personalize.CLASS_READONLY}  (r)"]


@pytest.mark.parametrize("as_json", [False, True])
def test_a_refusal_is_plain_text_for_a_person_and_whole_in_json(as_json, monkeypatch, vault: Path, capsys) -> None:
    from evermatter import cli_ops, product_invoke

    def refuse(*_args, **_kwargs):
        raise cli_ops.OpError("EXAMPLE", _CODED, _CODED)

    monkeypatch.setattr(product_invoke, "invoke_prepared", refuse)
    code, out, err = _run(["ask_memory", "progressive", *(["--json"] if as_json else [])], capsys)

    assert code == 1
    if as_json:
        assert json.loads(out)["error"]["message"] == _CODED
    else:
        assert err == f"Error [EXAMPLE]: {_SHOWN}\n{_SHOWN}\n"


def test_a_folder_name_is_plain_text_in_every_line_of_a_command(tmp_path: Path, capsys) -> None:
    root = tmp_path / _CODED
    (root / "Knowledge Base").mkdir(parents=True)
    (root / f"Reference {_CODED}").mkdir()
    (root / f"Reference {_CODED}" / "note.md").write_text("# Note\n", encoding="utf-8")
    code, out, _err = _run(["personalize", "--vault", str(root), "--dry-run"], capsys)

    assert (code, out.count(_SHOWN)) == (0, 2), out
    assert [char for char in out if char != "\n" and unicodedata.category(char) == "Cc"] == []


@pytest.mark.parametrize(
    ("argv", "shown"),
    [
        (["doctor"], _SHOWN),
        (["doctor", "--json"], _CODED),
        (["intake", "status"], _CODED),
        (["maintain"], _SHOWN),
        (["maintain", "--json"], _CODED),
    ],
)
def test_a_command_prints_plain_text_unless_it_prints_json(argv, shown, monkeypatch, capsys) -> None:
    from evermatter import __main__ as cli

    def told(_argv) -> int:
        print(_CODED)
        sys.stderr.writelines([_CODED, "\n"])
        return 0

    monkeypatch.setattr(cli, "_COMMANDS", {"doctor": told, "intake": told})
    monkeypatch.setattr(cli, "_simple_maintain_main", told)

    assert cli._dispatch_main(argv) == 0
    said = capsys.readouterr()
    if "--json" in argv:
        shown = shown.replace("\x9b", "\\u009b").replace("\x7f", "\\u007f")  # JSON leaves these two as they are
    # What a command says on stderr is for a person each time.
    assert (said.out, said.err) == (f"{shown}\n", f"{_SHOWN}\n")


def test_the_json_of_a_command_holds_no_control_code_and_the_same_value(vault: Path, monkeypatch, capsys) -> None:
    """Catches a saved title in JSON output that the terminal obeys instead of showing."""
    from evermatter import product_invoke

    monkeypatch.setattr(product_invoke, "invoke_prepared", lambda *_args, **_kwargs: {"title": _CODED})
    code, out, _err = _run(["ask_memory", "progressive", "--json"], capsys)

    assert code == 0 and json.loads(out)["data"]["title"] == _CODED
    assert [char for char in out if char != "\n" and unicodedata.category(char) == "Cc"] == []


def test_a_command_that_draws_a_screen_writes_to_the_terminal_itself(monkeypatch, capsys) -> None:
    from evermatter import __main__ as cli

    streams = sys.stdout, sys.stderr
    monkeypatch.setitem(cli._COMMANDS, "tui", lambda _argv: int((sys.stdout, sys.stderr) != streams))

    assert cli._dispatch_main(["tui"]) == 0


def test_edit_memory_value_plain_string(vault: Path, capsys) -> None:
    with pytest.warns(DeprecationWarning):
        code, out, err = _run(
            [
                "edit_memory",
                _INSIGHT,
                "--why",
                "set domain",
                "--field",
                "domain",
                "--value",
                "retrieval",
                "--response-detail",
                "full",
                "--json",
            ],
            capsys,
        )
    assert code == 0, err
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    assert payload["data"]["diagnostics"]["new_value"] == "retrieval"
    assert "domain: retrieval" in (vault / _INSIGHT).read_text(encoding="utf-8")


def test_edit_memory_cli_help_advertises_operation_and_hides_legacy_flags(capsys) -> None:
    code, out, err = _run(["edit_memory", "--help"], capsys)

    assert code == 0, err
    assert "--operation" in out
    for legacy in ("--new-body", "--old-string", "--edits", "--row-key", "--field"):
        assert legacy not in out


def test_edit_memory_cli_primary_operation_is_normalized_before_invocation(
    vault: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict] = []

    def fake_invoke(command, *injected, **kwargs):  # noqa: ANN001, ARG001
        calls.append(kwargs)
        return {"ok": True, "status": "committed", "mutated": True, "paths": []}

    monkeypatch.setattr(writer_lease, "invoke_command", fake_invoke)
    code, out, err = _run(
        [
            "edit_memory",
            _INSIGHT,
            "--why",
            "primary operation",
            "--operation",
            '{"kind":"replace_string","old_string":"Before","new_string":"After"}',
            "--json",
        ],
        capsys,
    )

    assert code == 0, f"{err}\n{out}"
    assert len(calls) == 1
    assert calls[0].pop("idempotency_key") is None
    # An in-process write with no key waits out contention; nothing is stored for a replay.
    assert calls[0].pop("absorb_unkeyed") is True
    assert calls == [
        {
            "path": _INSIGHT,
            "why": "primary operation",
            "validate_only": False,
            "operation": {
                "kind": "replace_string",
                "old_string": "Before",
                "new_string": "After",
                "replace_all": False,
                "validate_only": False,
            },
        }
    ]


def test_edit_memory_cli_legacy_frontmatter_value_keeps_json_coercion(
    vault: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[dict] = []

    def fake_invoke(command, *injected, **kwargs):  # noqa: ANN001, ARG001
        calls.append(kwargs)
        return {"ok": True, "status": "committed", "mutated": True, "paths": []}

    monkeypatch.setattr(writer_lease, "invoke_command", fake_invoke)
    with pytest.warns(DeprecationWarning):
        code, out, err = _run(
            [
                "edit_memory",
                _INSIGHT,
                "--why",
                "legacy frontmatter patch",
                "--field",
                "review_count",
                "--value",
                "5",
                "--json",
            ],
            capsys,
        )

    assert code == 0, f"{err}\n{out}"
    assert calls[0]["operation"] == {
        "kind": "patch_frontmatter",
        "field": "review_count",
        "value": 5,
        "allow_curated": False,
        "validate_only": False,
    }


def test_edit_memory_cli_rejects_primary_and_hidden_legacy_flags_together(
    vault: Path, capsys
) -> None:
    code, out, err = _run(
        [
            "edit_memory",
            _INSIGHT,
            "--why",
            "ambiguous",
            "--operation",
            '{"kind":"replace_tags","tags":[]}',
            "--field",
            "status",
            "--value",
            "active",
            "--json",
        ],
        capsys,
    )

    assert code == 1, err
    assert json.loads(out)["error"]["code"] == "INVALID_EDIT"


def test_malformed_field_exits_2(vault: Path, capsys) -> None:
    code, _out, err = _run(
        [
            "remember",
            "--title",
            "x",
            "--content",
            "# x\n\n## Claim\n\ny\n",
            "--field",
            "bogus",
        ],
        capsys,
    )
    assert code == 2
    assert "Error [USAGE]" in err
    assert "KEY=VALUE" in err


def test_tier2_op_disabled_emits_unavailable(
    vault: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_TIER2", "1")
    code, _out, err = _run(["query_dataset", "some.csv"], capsys)
    assert code == 2
    assert "Error [UNAVAILABLE]" in err
    assert "tier-2 disabled" in err
    assert "query_dataset" in err


def test_missing_required_arg_exits_2(vault: Path, capsys) -> None:
    code, _out, err = _run(["read_memory"], capsys)
    assert code == 2
    assert "Error [USAGE]" in err


def test_op_error_exits_1_with_code(vault: Path, capsys) -> None:
    code, _out, err = _run(["read_memory", "Notes/Insights/does-not-exist"], capsys)
    assert code == 1
    assert "Error [NOT_FOUND]" in err


def test_op_error_json_envelope(vault: Path, capsys) -> None:
    code, out, _ = _run(["read_memory", "Notes/Insights/does-not-exist", "--json"], capsys)
    assert code == 1
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is False
    assert payload["error"]["code"] == "NOT_FOUND"


def test_reserved_path_cli_outcomes_are_presence_independent(
    vault: Path,
    capsys,
) -> None:
    read_argv = ["read_memory", "Knowledge Base/_Consolidation/runs/run.json", "--json"]
    write_argv = [
        "manage_memory_file",
        "--operation",
        "create",
        "--path",
        "Knowledge Base/_Consolidation/runs/run.json",
        "--content",
        "secret",
        "--json",
    ]

    absent_read_code, absent_read_out, _ = _run(read_argv, capsys)
    absent_write_code, absent_write_out, _ = _run(write_argv, capsys)
    private_run = vault / "Knowledge Base" / "_Consolidation" / "runs" / "run.json"
    private_run.parent.mkdir(parents=True)
    private_run.write_text("private", encoding="utf-8")
    present_read_code, present_read_out, _ = _run(read_argv, capsys)
    present_write_code, present_write_out, _ = _run(write_argv, capsys)

    absent_read = json.loads(absent_read_out.strip().splitlines()[-1])
    absent_write = json.loads(absent_write_out.strip().splitlines()[-1])
    present_read = json.loads(present_read_out.strip().splitlines()[-1])
    present_write = json.loads(present_write_out.strip().splitlines()[-1])
    assert absent_read_code == present_read_code == 1
    assert absent_read == present_read
    assert absent_read["error"]["code"] == "NOT_FOUND"
    assert absent_write_code == present_write_code == 1
    assert absent_write == present_write
    assert absent_write["error"]["code"] == "RESERVED_PATH"
    assert private_run.read_text(encoding="utf-8") == "private"


def test_process_media_cli_process_status_and_retry(vault: Path, capsys) -> None:
    binary = vault / "Knowledge Base/Evidence/Audio/cli-contract.m4a"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"tiny media")
    relative = binary.relative_to(vault).as_posix()

    code, out, err = _run(
        ["process_media", "--path", relative, "--operation", "process", "--json"], capsys
    )
    assert code == 0, err
    processed = json.loads(out.strip().splitlines()[-1])["data"]
    assert processed["path"] == relative
    store = media_jobs.MediaJobStore(vault)
    claimed = store.claim_next()
    assert claimed is not None
    store.mark(claimed.id, media_jobs.BLOCKED, "ExtractionUnavailable: engine absent")

    code, out, err = _run(["process_media", "--operation", "status", "--json"], capsys)
    assert code == 0, err
    status = json.loads(out.strip().splitlines()[-1])["data"]
    assert status["counts"][media_jobs.BLOCKED] == 1
    assert status["index_refresh"]["count"] == 0
    assert status["index_refresh"]["retryable"] is False

    code, out, err = _run(
        ["process_media", "--path", relative, "--operation", "retry", "--json"], capsys
    )
    assert code == 0, err
    retried = json.loads(out.strip().splitlines()[-1])["data"]
    assert retried["requeued"] == 1
    assert retried["state"] == media_jobs.PENDING


@pytest.mark.parametrize(
    ("args", "expected_code"),
    [
        (["--operation", "invalid"], "INVALID_MEDIA_OPERATION"),
        (["--path", "Knowledge Base/Evidence/Audio/missing.m4a"], "MEDIA_NOT_FOUND"),
        (["--path", "Knowledge Base/Evidence/Audio/unsupported.bin"], "UNSUPPORTED_MEDIA"),
        (["--path", "../outside.m4a"], "MEDIA_PATH_OUTSIDE_KB"),
    ],
)
def test_process_media_cli_uses_shared_error_codes(
    vault: Path, capsys, args: list[str], expected_code: str
) -> None:
    code, out, _err = _run(["process_media", *args, "--json"], capsys)

    assert code == 1
    assert json.loads(out.strip().splitlines()[-1])["error"]["code"] == expected_code


def test_unknown_field_key_rejected(vault: Path, capsys) -> None:
    code, _out, err = _run(
        [
            "remember",
            "--title",
            "x",
            "--content",
            "# x\n\n## Claim\n\ny\n",
            "--field",
            "bogus=1",
        ],
        capsys,
    )
    assert code == 1
    assert "UNKNOWN_PARAM" in err


def test_simple_ask_alias_uses_compact_product_defaults(vault: Path, capsys) -> None:
    code, out, err = _run(["ask", "metabolism", "--json"], capsys)
    assert code == 0, err
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    hits = payload["data"]["hits"]
    assert isinstance(hits, list)
    assert hits, "ask should surface fixture notes"
    assert hits[0]["excerpt"]
    assert "signals" not in hits[0]


def test_legacy_find_alias_matches_simple_ask(vault: Path, capsys) -> None:
    code, out, err = _run(["find", "metabolism", "--json"], capsys)
    assert code == 0, err
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    hits = payload["data"]["hits"]
    assert hits, "find should remain a compatibility alias for ask"
    assert hits[0]["excerpt"]
    assert "signals" not in hits[0]


def test_legacy_find_lean_cli_skips_missing_model_lanes_without_warnings(
    vault: Path,
    capsys,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main_module = importlib.import_module("evermatter.__main__")
    for name in (
        "EVERMATTER_DISABLE_EMBEDDINGS",
        "EVERMATTER_DISABLE_RANKING",
        "EVERMATTER_DISABLE_CLIP",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(main_module, "_module_available", lambda _name: False)
    caplog.set_level(logging.DEBUG)

    code, out, err = _run(["find", "metabolism", "--json"], capsys)

    assert code == 0, err
    assert json.loads(out.strip().splitlines()[-1])["data"]["hits"]
    assert "EVERMATTER_DISABLE_EMBEDDINGS" not in os.environ
    assert "EVERMATTER_DISABLE_RANKING" not in os.environ
    assert "EVERMATTER_DISABLE_CLIP" not in os.environ
    diagnostics = "\n".join(record.getMessage() for record in caplog.records)
    assert "No module named 'torch'" not in diagnostics
    assert "sentence-transformers not installed" not in diagnostics
    assert "search unavailable" not in diagnostics


def test_simple_ask_alias_can_request_deep_context(vault: Path, capsys) -> None:
    code, out, err = _run(["ask", "metabolism", "--deep", "--json"], capsys)
    assert code == 0, err
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    assert {"hits", "pack"} <= set(payload["data"])


def test_generated_remember_command_writes(vault: Path, capsys) -> None:
    code, out, err = _run(
        [
            "remember",
            "--content",
            "# Product command memory\n\n## Claim\n\nProduct commands write through canonical note.\n",
            "--title",
            "Product command memory",
            "--field",
            "status=draft",
            "--json",
        ],
        capsys,
    )
    assert code == 0, err
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["success"] is True
    written = vault / payload["data"]["path"]
    assert written.exists()
    assert "Product commands write through canonical note" in written.read_text(encoding="utf-8")


def test_simple_capture_alias_routes_to_source_and_evidence(vault: Path, capsys) -> None:
    code, out, err = _run(
        [
            "capture",
            "raw source body",
            "--title",
            "Simple raw source",
            "--source-type",
            "correspondence",
            "--json",
        ],
        capsys,
    )
    assert code == 0, err
    source_payload = json.loads(out.strip().splitlines()[-1])
    assert source_payload["success"] is True
    assert "/Sources/Correspondence/" in source_payload["data"]["path"]

    code2, out2, err2 = _run(
        [
            "capture",
            "proof body",
            "--as",
            "evidence",
            "--scope",
            "simple-case",
            "--category",
            "receipts",
            "--filename",
            "proof.txt",
            "--json",
        ],
        capsys,
    )
    assert code2 == 0, err2
    evidence_payload = json.loads(out2.strip().splitlines()[-1])
    assert evidence_payload["success"] is True
    assert "Evidence/simple-case/receipts/proof.txt" in evidence_payload["data"]["path"]


def test_simple_review_connect_and_maintain_aliases(vault: Path, capsys) -> None:
    code, out, err = _run(["review", "--limit", "3", "--json"], capsys)
    assert code == 0, err
    review_payload = json.loads(out.strip().splitlines()[-1])
    assert review_payload["success"] is True
    assert "items" in review_payload["data"]

    code2, out2, err2 = _run(["maintain", "--json"], capsys)
    assert code2 == 0, err2
    maintain_payload = json.loads(out2.strip().splitlines()[-1])
    assert maintain_payload["success"] is True
    assert "findings" in maintain_payload["data"]

    code3, out3, err3 = _run(
        [
            "connect",
            "--path",
            "Notes/Insights/progressive-disclosure-without-mode-fragmentation",
            "--json",
        ],
        capsys,
    )
    assert code3 == 0, err3
    connect_payload = json.loads(out3.strip().splitlines()[-1])
    assert connect_payload["success"] is True
    assert isinstance(connect_payload["data"], list)


def test_simple_maintain_reconcile_forwards_the_graph_reset_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main_module = importlib.import_module("evermatter.__main__")
    captured: list[str] = []
    monkeypatch.setattr(
        main_module,
        "_core_op_main",
        lambda argv: captured.extend(argv) or 0,
    )

    assert main_module._simple_maintain_main(["--reconcile", "--rebuild-graph"]) == 0
    assert captured == ["maintain_memory", "--mode", "reconcile", "--rebuild-graph"]

    with pytest.raises(SystemExit):
        main_module._simple_maintain_main(["--rebuild-graph"])


def test_partial_review_human_output_shows_unknown_total(capsys) -> None:
    from evermatter import __main__ as main_module

    main_module._print_review_human({"items": [], "shown": 0, "total": None, "truncated": None, "note": "More items remain."})
    output = capsys.readouterr().out
    assert "0 shown, total unknown" in output and "More items remain." in output
    assert "Nothing needs attention" not in output


def test_simple_review_human_output_and_triage(vault: Path, capsys) -> None:
    code, out, err = _run(["review", "--limit", "1"], capsys)
    assert code == 0, err
    assert "Epistemic Inbox" in out
    assert "evermatter://review/" in out
    assert '"items"' not in out

    code2, out2, err2 = _run(["review", "--limit", "1", "--json"], capsys)
    assert code2 == 0, err2
    item = json.loads(out2.strip().splitlines()[-1])["data"]["items"][0]

    code3, out3, err3 = _run(
        ["review", "dismiss", item["ref"], "--why", "reviewed", "--json"],
        capsys,
    )
    assert code3 == 0, err3
    triage = json.loads(out3.strip().splitlines()[-1])["data"]
    assert triage["state"] == "dismissed"
    assert review_state.state_path(vault).exists()

    code4, out4, err4 = _run(["review", "reopen", item["ref"], "--json"], capsys)
    assert code4 == 0, err4
    assert json.loads(out4.strip().splitlines()[-1])["data"]["state"] == "open"

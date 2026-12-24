from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from test_write_no_loss import _mcp, _mcp_call

from evermatter import (
    capabilities,
    commands,
    schema,
    server,
    source_closure,
    write_intake,
    write_intake_kept,
)
from evermatter import vault as vault_module
from evermatter.__main__ import main as cli_main
from evermatter.governance import principal as principal_module

MISSING = "Knowledge Base/Sources/Articles/uncaptured-original"
BODY = {
    "content": "## Claim\n\nA draft derived conclusion.\n",
    "title": "Surface source closure",
    "note_type": "insight",
    "status": "draft",
    "sources": [MISSING],
}


def _assert_error(error: dict) -> None:
    assert error == {
        "code": "UNRESOLVED_SOURCE_CITATION",
        "message": "one or more explicit sources do not resolve to captured material",
        "remediation": source_closure.UNRESOLVED_REMEDIATION,
        "unresolved_sources": [MISSING],
        "unresolved_source_count": 1,
        "unresolved_sources_truncated": False,
    }


def _remember_command() -> commands.Command:
    return next(
        command
        for command in commands.product_commands_for("mcp", expose_tier2=True)
        if command.name == "remember"
    )


def _mcp_error(vault: Path) -> dict:
    command = _remember_command()
    descriptor = capabilities.ActiveSurfaceDescriptor(
        surface="mcp",
        profile="product",
        tier2_enabled=True,
        product_commands=(command.name,),
    )
    injected = (vault, schema.load_source_schema(vault)) if command.needs_schema else (vault,)
    wrapped = commands.bind_vault(
        command.leaf,
        *injected,
        name=command.name,
        description=command.doc,
        command=command,
        surface_descriptor=descriptor,
    )
    with principal_module.request_scope(principal_module.owner_principal(surface="mcp")):
        result = wrapped(**BODY, response_detail="full")
    # The compact MCP refusal is the agent's own shape; `full` keeps the shared public block.
    assert result["diagnostics"]["success"] is False
    assert result["diagnostics"]["mutated"] is False
    return result["diagnostics"]["error"]


def _shared_block(error: dict) -> dict:
    """The public error block without what a kept save adds beside it.

    Each door keeps a refused save's input under its own caller, so the kept reference and the redeem call
    differ per door; the block they share is what is left once the kept fields are set aside.
    """
    shared = dict(error)
    assert shared.pop("fate") == write_intake_kept.INPUT_KEPT
    held = shared.pop("kept")
    assert held["redeem"] and held["ref"].startswith(write_intake.REF_PREFIX)
    assert shared.pop("kept_diagnostics")["kept_state"] == "kept"
    return shared


def _rest_client(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    monkeypatch.setattr(server, "load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "source-closure-test")
    return TestClient(server.build_server(require_auth=False).http_app())


def _run_cli(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, dict]:
    try:
        code = cli_main(argv)
    except SystemExit as error:
        code = error.code if isinstance(error.code, int) else 1
    output = capsys.readouterr().out.strip().splitlines()[-1]
    return code, json.loads(output)


def test_mcp_rest_and_cli_json_share_source_closure_envelope(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mcp = _mcp_error(vault)

    client = _rest_client(vault, monkeypatch)
    response = client.post(
        "/api/remember",
        json=BODY,
        headers={"Authorization": "Bearer source-closure-test"},
    )
    assert response.status_code == 400, response.text
    rest = response.json()["error"]

    code, cli_payload = _run_cli(
        [
            "remember",
            "--content",
            BODY["content"],
            "--title",
            BODY["title"],
            "--field",
            "note_type=insight",
            "--field",
            "status=draft",
            "--field",
            f"sources={MISSING}",
            "--json",
        ],
        capsys,
    )
    assert code == 1
    cli = cli_payload["error"]

    _assert_error(_shared_block(mcp))
    assert _shared_block(rest) == _shared_block(mcp)
    assert _shared_block(cli) == _shared_block(mcp)


def test_cli_human_output_names_where_a_refused_save_is_kept(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Defect: a refused CLI save kept its input, but only `--json` named the reference, so a person running the
    command could not find or resend the kept save."""
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(vault))
    code = cli_main([
        "remember", "--content", BODY["content"], "--title", BODY["title"],
        "--field", "note_type=insight", "--field", "status=draft", "--field", f"sources={MISSING}",
    ])

    assert code == 1
    assert f"Kept as {write_intake.REF_PREFIX}" in capsys.readouterr().err


def test_the_terminal_ui_error_names_where_a_refused_save_is_kept() -> None:
    """Defect: the terminal UI showed a refused save's remediation and dropped the sentence that names its kept reference."""
    from evermatter.cli_ops import OpError
    from evermatter.tui.backend import BackendError

    refused = OpError("SOURCE_NOT_FOUND", "a source is missing", "Preserve the source, then send the save again.")
    refused.kept = {"ref": f"{write_intake.REF_PREFIX}abc", "redeem": {}}  # type: ignore[attr-defined]
    refused.kept_fate = "Your input is kept."  # type: ignore[attr-defined]
    refused.kept_diagnostics = {"kept_state": "kept"}  # type: ignore[attr-defined]

    shown = BackendError.from_exception(refused)

    assert shown.remediation == (
        f"Your input is kept. Kept as {write_intake.REF_PREFIX}abc. Preserve the source, then send the save again."
    )


def test_openapi_documents_bounded_source_closure_fields(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    schema_doc = _rest_client(vault, monkeypatch).get("/api/openapi.json").json()
    error = schema_doc["components"]["schemas"]["Error"]

    assert error["additionalProperties"] is False
    assert error["properties"]["unresolved_sources"]["maxItems"] == 8
    assert error["properties"]["unresolved_source_count"]["type"] == "integer"
    assert error["properties"]["unresolved_sources_truncated"]["type"] == "boolean"


def test_human_cli_renders_source_closure_code_message_and_remediation(
    vault: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    try:
        code = cli_main(
            [
                "remember",
                "--content",
                BODY["content"],
                "--title",
                BODY["title"],
                "--field",
                "note_type=insight",
                "--field",
                "status=draft",
                "--field",
                f"sources={MISSING}",
            ]
        )
    except SystemExit as error:
        code = error.code if isinstance(error.code, int) else 1
    captured = capsys.readouterr()
    rendered = captured.out + captured.err

    assert code == 1
    assert "UNRESOLVED_SOURCE_CITATION" in rendered
    assert "do not resolve to captured material" in rendered
    assert "cite_as" in rendered


@pytest.mark.parametrize("named_by", ["reply-path", "heading", "page-title"])
@pytest.mark.parametrize("door", ["create", "set-field", "observation"])
def test_evidence_kept_as_markdown_is_cited_by_every_name_it_is_served_under(
    vault: Path, monkeypatch: pytest.MonkeyPatch, door: str, named_by: str,
) -> None:
    """Defect: a Markdown original has no identity of its own, so a save that cited it by the path of its own reply, or
    by a title that a read serves, was refused as uncaptured material."""
    mcp = _mcp(monkeypatch)

    def call(tool: str, arguments: dict) -> dict:
        reply = _mcp_call(mcp, tool, arguments)
        assert not reply.get("error"), reply["error"]
        return reply

    kept = call("save_evidence", {
        "scope": "harbour", "category": "plans", "name": "quay.md", "text": "# Quay plan\n\nThe quay opens in spring.",
    })
    name = {"reply-path": kept["path"], "heading": "Quay plan", "page-title": "Evidence: quay.md"}[named_by]
    text = "# Quay opening\n\n## Observations\n\n- [finding] The quay opens in spring. #quay\n"
    cites = {"sources": [name]} if door == "create" else {}
    call("create_note", {"title": "Quay opening", "content": text, "unlinked_reason": "It stands alone.", **cites})
    if door == "set-field":
        call("edit_note", {
            "note": "Quay opening", "action": "set_fields", "fields": {"sources": [name]}, "why": "Name the source.",
        })
    elif door == "observation":
        call("add_observation", {
            "note": "Quay opening", "category": "finding", "text": "The plan names the season.",
            "links": [{"relation": "derived_from", "page": name}],
        })

    note, page = next(vault.rglob("Quay opening.md")), next(vault.rglob("quay-notes.md"))
    cited = vault_module.parse_frontmatter(note.read_text(encoding="utf-8"))[0]["sources"]
    assert [vault_module.split_wikilink_target(value)[0].endswith("/plans/quay-notes") for value in cited] == [True]
    assert "Quay opening" in str(vault_module.parse_frontmatter(page.read_text(encoding="utf-8"))[0]["ingested_into"])


def test_a_field_cites_a_page_whose_title_starts_like_an_external_locator(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a title such as `Evidence: ferry.txt` was read as an external locator, so no page could be cited by it."""
    mcp = _mcp(monkeypatch)
    _mcp_call(mcp, "save_evidence", {
        "scope": "harbour", "category": "plans", "name": "ferry.txt", "text": "The ferry leaves at noon.",
    })
    text = "# Ferry times\n\n## Observations\n\n- [finding] The ferry leaves at noon. #ferry\n"
    _mcp_call(mcp, "create_note", {"title": "Ferry times", "content": text, "unlinked_reason": "It stands alone."})

    def cite(value: str) -> dict:
        return _mcp_call(mcp, "edit_note", {
            "note": "Ferry times", "action": "set_fields", "fields": {"sources": [value]}, "why": "Name the source.",
        })

    assert cite("message: 4411")["error"]["code"] == source_closure.UNRESOLVED_CODE
    reply = cite("Evidence: ferry.txt")

    assert not reply.get("error"), reply["error"]

"""An agent declares the terms a recording's speech should contain.

`manage_memory` (MCP) and `process_media` carry `hints`; REST and CLI generate their schemas from the same command
registry, so `tests/test_rest_registry.py` pins their parameters. The upload file handle is tested with the other
uploads, in `tests/test_agent_upload_handoff.py`.
"""

from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path

import pytest
from fastmcp import Client

from evermatter import (
    call_ledger,
    commands,
    extract,
    media_jobs,
    media_models,
    preserve,
    speech_hints,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.cli_ops import OpError


@pytest.fixture
def build(vault, monkeypatch, tmp_path):
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    monkeypatch.setenv("EVERMATTER_WRITER_LEASE_STATE_DIR", str(tmp_path / "writer-lease"))
    monkeypatch.setenv("EVERMATTER_CALL_LEDGER_DIR", str(tmp_path / "ledger"))
    monkeypatch.delenv("EVERMATTER_DISABLE_TIER2", raising=False)
    call_ledger.reset_chain_cache()
    yield lambda: server_module.build_server(require_auth=False)
    writer_lease.reset_managers_for_tests()


def door(mcp, operation: str, arguments: dict) -> dict:
    """One `manage_memory` call through a real MCP client; the body the agent reads."""

    async def run():
        async with Client(mcp) as client:
            result = await client.call_tool("manage_memory", {"operation": operation, "arguments": arguments}, raise_on_error=False)
        body = result.structured_content
        if isinstance(body, dict) and set(body) == {"result"} and isinstance(body["result"], dict):
            body = body["result"]
        return body if body is not None else json.loads(" ".join(getattr(block, "text", "") for block in result.content))

    return asyncio.run(run())


def recording(vault: Path, name: str) -> tuple[str, Path]:
    binary = vault / "Knowledge Base" / "Evidence" / "Recordings" / name
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"stand-in recording bytes")
    return binary.relative_to(vault).as_posix(), binary.with_name(binary.name + ".md")


def pinned(sidecar: Path) -> object:
    return preserve.speech_hints_pin(sidecar.read_text(encoding="utf-8"))


def _recorded(vault: Path, name: str) -> tuple[str, Path]:
    """A recording with a queued job and no declaration."""
    relative, sidecar = recording(vault, name)
    commands.op_process_media(vault, path=relative, operation="process")
    return relative, sidecar


def _no_new_job_or_page(vault: Path, sidecar: Path, page: bytes) -> bool:
    store = media_jobs.MediaJobStore(vault)
    return sidecar.read_bytes() == page and len(store.pending_jobs()) == 1


def test_the_mcp_door_declares_terms_on_process_and_replaces_or_clears_them_on_reprocess(build, vault: Path) -> None:
    relative, sidecar = recording(vault, "call.mp3")
    mcp = build()

    queued = door(mcp, "media.process", {"path": relative, "hints": ["Vantor", "Mu 630"]})
    assert "error" not in queued, queued
    assert pinned(sidecar) == ["Vantor", "Mu 630"]
    assert media_jobs.MediaJobStore(vault).next_pending() is not None

    replaced = door(mcp, "media.reprocess", {"path": relative, "hints": ["Kestrel"]})
    assert "error" not in replaced, replaced
    assert pinned(sidecar) == ["Kestrel"]

    cleared = door(mcp, "media.reprocess", {"path": relative, "hints": []})
    assert "error" not in cleared, cleared
    assert pinned(sidecar) is None


def test_process_media_pins_the_declared_terms_on_the_sidecar(vault: Path) -> None:
    relative, sidecar = _recorded(vault, "call.mp3")

    commands.op_process_media(vault, path=relative, operation="reprocess", hints=["Vantor", "Mu 630"])

    assert pinned(sidecar) == ["Vantor", "Mu 630"]
    assert media_jobs.MediaJobStore(vault).next_pending() is not None


def test_reprocess_without_hints_keeps_the_pin_and_an_empty_list_clears_it(vault: Path) -> None:
    relative, sidecar = _recorded(vault, "call.mp3")
    commands.op_process_media(vault, path=relative, operation="reprocess", hints=["Vantor"])

    commands.op_process_media(vault, path=relative, operation="reprocess")
    assert pinned(sidecar) == ["Vantor"]

    commands.op_process_media(vault, path=relative, operation="reprocess", hints=[])
    assert pinned(sidecar) is None


def test_an_empty_declaration_on_process_names_reprocess_as_the_way_to_clear_it(vault: Path) -> None:
    relative, sidecar = _recorded(vault, "call.mp3")
    page = sidecar.read_bytes()

    with pytest.raises(OpError) as refused:
        commands.op_process_media(vault, path=relative, operation="process", hints=[])

    assert "reprocess it with hints: []" in json.dumps(refused.value.as_public_dict())
    assert sidecar.read_bytes() == page


@pytest.mark.parametrize(
    ("hints", "rule"),
    [
        (["x" * (speech_hints.hints_policy().term_max_characters + 1)], "characters"),
        (["one\ntwo"], "one line"),
        (["Zoe\u0301"], "NFC"),
        ([""], "must not be empty"),
        ([f"Term {number}" for number in range(speech_hints.hints_policy().max_terms + 1)], "hint terms; got"),
    ],
    ids=["overlong-term", "two-lines", "not-nfc", "empty-term", "too-many-terms"],
)
def test_a_declaration_the_validator_refuses_names_the_rule_and_changes_nothing(
    vault: Path, hints: list[str], rule: str
) -> None:
    relative, sidecar = _recorded(vault, "call.mp3")
    page = sidecar.read_bytes()

    with pytest.raises(OpError) as refused:
        commands.op_process_media(vault, path=relative, operation="reprocess", hints=hints)

    assert rule in json.dumps(refused.value.as_public_dict())
    assert _no_new_job_or_page(vault, sidecar, page)


def test_hints_for_a_document_are_refused_and_queue_no_job(vault: Path) -> None:
    document = vault / "Knowledge Base" / "Evidence" / "Docs" / "contract.pdf"
    document.parent.mkdir(parents=True, exist_ok=True)
    document.write_bytes(b"%PDF-1.4\n%stand-in\n")

    with pytest.raises(OpError) as refused:
        commands.op_process_media(
            vault, path=document.relative_to(vault).as_posix(), operation="process", hints=["Vantor"]
        )

    assert refused.value.code == "HINTS_NOT_APPLICABLE" and "audio and video" in refused.value.as_public_dict()["message"]
    assert not media_jobs.job_store_path(vault).exists() or media_jobs.MediaJobStore(vault).next_pending() is None


@pytest.mark.parametrize(
    ("budget", "engine_takes_hints", "says"),
    [(0, True, "budget is 0"), (220, False, "(stand-in)"), (220, True, None)],
    ids=["budget-0", "engine-without-hints", "engine-applies-hints"],
)
def test_the_reply_says_when_the_configured_engine_applies_no_hints(
    vault: Path, monkeypatch: pytest.MonkeyPatch, budget: int, engine_takes_hints: bool, says: str | None
) -> None:
    monkeypatch.setattr(
        extract, "get_transcriber",
        lambda: types.SimpleNamespace(supports_hints=engine_takes_hints, hints_budget=budget, family="stand-in"),
    )
    relative, sidecar = recording(vault, "call.mp3")

    reply = commands.op_process_media(vault, path=relative, operation="process", hints=["Vantor"])

    warnings = " ".join(reply.get("warnings", []))
    assert (says in warnings) if says else ("Hint terms are off" not in warnings)
    assert pinned(sidecar) == ["Vantor"]  # the recording keeps its declaration whatever the engine


def test_the_reply_says_when_the_recording_terms_layer_is_switched_off(
    vault: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    """`speech.hints.layers.recording: false` — the declaration lands and the reply names the off layer."""
    monkeypatch.setattr(
        extract, "get_transcriber",
        lambda: types.SimpleNamespace(supports_hints=True, hints_budget=220, family="stand-in"),
    )
    shipped = media_models.model_spec

    def patched(kind: str) -> dict:
        spec = shipped(kind)
        if kind == "speech":
            layers = {**spec["hints"].get("layers", {}), "recording": False}
            spec = {**spec, "hints": {**spec["hints"], "layers": layers}}
        return spec

    monkeypatch.setattr(media_models, "model_spec", patched)
    speech_hints.hints_policy.cache_clear()  # the policy is read once per process
    request.addfinalizer(speech_hints.hints_policy.cache_clear)
    relative, sidecar = recording(vault, "call.mp3")

    reply = commands.op_process_media(vault, path=relative, operation="process", hints=["Vantor"])

    warnings = " ".join(reply.get("warnings", []))
    assert "does not use a recording's own terms yet" in warnings
    assert pinned(sidecar) == ["Vantor"]  # the recording keeps its declaration whatever the layer

"""A download reply tells the agent who opens each file, with the proof to compare, and names refused pages.

A sandboxed agent that tried to fetch a person's link itself read the failed lookup as an Evermatter outage.
"""
from __future__ import annotations

import hashlib

import pytest

from exomem import cloud_cell, commands, preserve
from exomem.governance.principal import owner_principal, request_scope


def _stored(vault):
    content = "a preserved original the person asked for\n" * 40
    captured = preserve.preserve(vault, scope="Test", category="samples", filename="label.txt", content=content)
    return captured.path, content.encode()


def _download(vault, pages):
    with request_scope(owner_principal(surface="mcp")):
        return commands.op_transfer_artifact(vault, operation="download", artifacts=pages)


@pytest.mark.parametrize(
    ("delivery", "says"),
    [
        ("https", "give the person its link to open on their own device"),
        ("cloud", "run its next_step on a computer with the command-line client and network"),
        ("resource", "read its MCP resource"),
    ],
)
def test_the_outcome_names_who_opens_the_file_and_its_proof(vault, monkeypatch, delivery, says):
    monkeypatch.setenv("EXOMEM_JWT_SIGNING_KEY", "private-authority")
    if delivery == "https":
        monkeypatch.setenv("EXOMEM_BASE_URL", "https://archive.example")
    else:
        monkeypatch.delenv("EXOMEM_BASE_URL", raising=False)
    if delivery == "cloud":
        monkeypatch.setenv(cloud_cell.CLOUD_MODE_ENV, "1")
    path, content = _stored(vault)

    reply = _download(vault, [path])

    outcome = reply["outcome"]
    assert outcome.startswith("Evermatter answered: 1 of 1 ready.")
    assert says in outcome
    assert f"{len(content)} bytes, SHA-256 {hashlib.sha256(content).hexdigest()}" in outcome
    assert "not an Evermatter outage" in outcome
    if delivery == "cloud":
        assert "link" not in outcome


def test_a_refused_page_is_counted_and_named(vault, monkeypatch):
    monkeypatch.setenv("EXOMEM_JWT_SIGNING_KEY", "private-authority")
    monkeypatch.setenv("EXOMEM_BASE_URL", "https://archive.example")
    path, _ = _stored(vault)

    reply = _download(vault, [path, "No Such Page"])

    assert reply["failed"] == 1
    assert reply["outcome"].startswith("Evermatter answered: 1 of 2 ready, 1 refused (No Such Page).")

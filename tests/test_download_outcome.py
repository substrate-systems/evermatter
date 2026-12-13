"""A download reply tells the person how each file opens, with the proof to compare, and names refused pages.

A sandboxed agent that fetches a person's link itself can read a failed lookup as an Evermatter outage.
"""
from __future__ import annotations

import hashlib

import pytest

from evermatter import cloud_cell, cloud_origin, command_surface, commands, preserve
from evermatter.governance.principal import owner_principal, request_scope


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
        ("https", "opens from its link on your own device"),
        ("cloud", "downloads with the Evermatter command-line client on a computer with network"),
        ("resource", "is readable here"),
    ],
)
def test_the_outcome_names_who_opens_the_file_and_its_proof(vault, monkeypatch, delivery, says):
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "private-authority")
    if delivery == "https":
        monkeypatch.setenv("EVERMATTER_BASE_URL", "https://archive.example")
    else:
        monkeypatch.delenv("EVERMATTER_BASE_URL", raising=False)
    if delivery == "cloud":
        monkeypatch.setenv(cloud_cell.CLOUD_MODE_ENV, "1")
    path, content = _stored(vault)

    reply = _download(vault, [path])

    outcome = reply["outcome"]
    assert outcome.startswith("1 of 1 files ready.")
    assert says in outcome
    assert f"{len(content)} bytes, SHA-256 {hashlib.sha256(content).hexdigest()}" in outcome
    assert "not an Evermatter outage" in reply["if_transfer_fails"]
    if delivery == "cloud":
        assert "link" not in outcome


def test_a_refused_page_is_counted_and_named(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "private-authority")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://archive.example")
    path, _ = _stored(vault)

    reply = _download(vault, [path, "No Such Page"])

    assert reply["failed"] == 1
    assert reply["outcome"].startswith("1 of 2 files ready; 1 could not be found or opened (No Such Page).")


@pytest.mark.parametrize(
    ("context", "leads"),
    [
        ("conversation", "Open this link while signed in to Evermatter to download"),
        (None, "Open this link while signed in to Evermatter to download"),
        ("coding", "downloads with the Evermatter command-line client on a computer with network"),
    ],
    ids=["conversation", "unknown", "coding"],
)
def test_a_cloud_link_leads_for_a_person_and_the_command_for_a_coding_client(
        vault, monkeypatch, context, leads):
    """A chat client can only offer the person a link; a coding agent runs the command itself."""
    monkeypatch.setenv(cloud_cell.CLOUD_MODE_ENV, "1")
    monkeypatch.setattr(command_surface, "gateway_client_context", lambda: context)
    monkeypatch.setattr(command_surface, "gateway_app_origin", lambda: "https://app.example.com")
    monkeypatch.setattr(cloud_origin, "upload_enabled", lambda: True)
    path, content = _stored(vault)

    reply = _download(vault, [path])

    (handed,) = reply["artifacts"]
    assert handed["link"].startswith("https://app.example.com/api/evermatter/cloud/download?path=")
    assert handed["next_step"].startswith("uvx evermatter@")
    outcome = reply["outcome"]
    assert outcome.startswith("1 of 1 files ready.")
    assert leads in outcome
    if context == "coding":
        assert f"{len(content)} bytes, SHA-256 {hashlib.sha256(content).hexdigest()}" in outcome
        assert "Open this link" not in outcome
    else:
        # The person needs the link itself in the line the agent repeats.
        assert handed["link"] in outcome
        # The person is told to sign in and when to reopen the link; the sentence's order is free.
        assert "sign in" in outcome
        assert "open the link again" in outcome

"""A download reply tells the person how each file opens, with the proof to compare, and names refused pages.

A sandboxed agent that fetches a person's link itself can read a failed lookup as an Evermatter outage.
"""
from __future__ import annotations

import hashlib
import string

import pytest

from evermatter import cloud_cell, cloud_origin, command_surface, commands, preserve
from evermatter.governance import scrubber
from evermatter.governance.principal import owner_principal, request_scope

#: What a Cloud reply says instead of a link; the skill's "Recover a stored original" names the same.
_EXPORT = '"Export everything" under "Your data" on your Home page holds every stored original, when Home offers it.'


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
        ("cloud", "has no download link here"),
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
        assert "Open this link" not in outcome and "uvx" not in outcome
        assert outcome.endswith(_EXPORT) and "own client" not in outcome
    else:
        assert "Export everything" not in outcome


def test_a_refused_page_is_counted_and_named(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_JWT_SIGNING_KEY", "private-authority")
    monkeypatch.setenv("EVERMATTER_BASE_URL", "https://archive.example")
    path, _ = _stored(vault)

    reply = _download(vault, [path, "No Such Page"])

    assert reply["failed"] == 1
    assert reply["outcome"].startswith("1 of 2 files ready; 1 could not be found or opened (No Such Page).")


@pytest.mark.parametrize("context", ["conversation", None, "coding"], ids=["conversation", "unknown", "coding"])
def test_a_cloud_link_leads_for_every_client_and_carries_no_command(vault, monkeypatch, context):
    """Every client gets the signed-in link and no command to run, a coding agent included."""
    monkeypatch.setenv(cloud_cell.CLOUD_MODE_ENV, "1")
    monkeypatch.setattr(command_surface, "gateway_client_context", lambda: context)
    monkeypatch.setattr(command_surface, "gateway_app_origin", lambda: "https://app.example.com")
    monkeypatch.setattr(cloud_origin, "upload_enabled", lambda: True)
    path, _content = _stored(vault)

    reply = _download(vault, [path])

    (handed,) = reply["artifacts"]
    assert handed["link"].startswith("https://app.example.com/api/evermatter/cloud/download?path=")
    assert "next_step" not in handed
    outcome = reply["outcome"]
    assert outcome.startswith("1 of 1 files ready.")
    assert "Open this link while signed in to Evermatter to download" in outcome
    # The person needs the link itself in the line the agent repeats.
    assert handed["link"] in outcome
    # The person is told to sign in and when to reopen the link; the sentence's order is free.
    assert "sign in" in outcome
    assert "open the link again" in outcome
    # The line can be repeated to the person as it is: nothing in it speaks to the agent, and it names no command.
    assert "assistant" not in outcome.lower() and "skill" not in outcome.lower()
    assert "uvx" not in outcome and "cloud download" not in outcome


@pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
@pytest.mark.parametrize(("name", "field_passes"), [
    # The `%2F` before a lowercase SHA-256 in a link joins the digest in prose; the field itself passes.
    (hashlib.sha256(b"an example original").hexdigest() + ".txt", True),
    # A name that reads as a credential, so the field is blanked too.
    (string.ascii_uppercase[:12] + string.ascii_lowercase[12:24] + string.digits + ".txt", False),
], ids=["digest-name", "credential-name"])
def test_the_outcome_never_holds_a_link_that_the_scrubber_cuts(vault, monkeypatch, name, field_passes, batch):
    """Defect this prevents: the person is told to open an address that the egress scrubber cut."""
    monkeypatch.setenv(cloud_cell.CLOUD_MODE_ENV, "1")
    monkeypatch.setattr(command_surface, "gateway_app_origin", lambda: "https://app.example.com")
    monkeypatch.setattr(cloud_origin, "upload_enabled", lambda: True)
    path = preserve.preserve(vault, scope="Test", category="samples", filename=name, content="kept\n").path
    assert path.endswith(f"/{name}")

    with request_scope(owner_principal(surface="mcp")):
        which = {"artifacts": [path]} if batch else {"artifact": path}
        reply = commands.op_transfer_artifact(vault, operation="download", **which)
    # What a client reads: every reply passes the output scrubber on its way out.
    sent = scrubber.scrub_value(reply)[0]

    handed = sent["artifacts"][0] if batch else sent
    outcome = sent["outcome"]
    assert "https://" not in outcome and "download?path=" not in outcome
    if field_passes:
        assert handed["link"].endswith(f"%2F{name}")
        assert ("is beside this line" if batch else "through `link`") in outcome
        assert "Export everything" not in outcome
    else:
        assert handed["link"] == scrubber.NOTICE
        assert outcome.endswith(_EXPORT)
        assert "beside this line" not in outcome and "through `link`" not in outcome

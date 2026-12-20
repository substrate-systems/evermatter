"""A download grant that names a region, rotation or tile is checked, and no route sends its whole file."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import asdict, replace

import pytest

from evermatter import artifact_recovery, upload_tokens

ROOT = "private-authority"
DEPLOYMENT = "deployment"
DESCRIPTOR = {"path": "Knowledge Base/Evidence/Archive/scan.png", "sha256": "0" * 64, "size": 0,
              "file_name": "scan.png", "mime_type": "image/png", "mime_type_source": "stored"}


def _grant(extra: dict, *, delivery: str = upload_tokens.ARTIFACT_HTTPS, principal=None,
           descriptor: dict = DESCRIPTOR, deployment: str = DEPLOYMENT, root: str = ROOT) -> str:
    """A signed grant carrying `extra` beside the required keys, as a later minter writes it."""
    from evermatter.governance.principal import owner_principal

    who = principal or owner_principal(surface="mcp")
    payload = {"principal": asdict(who), "artifact": descriptor, "deployment": deployment, **extra}
    return upload_tokens._signed_artifact(root, payload, delivery=delivery, exp=2_000_000_000)


def _check(token: str, *, delivery: str = upload_tokens.ARTIFACT_HTTPS):
    return upload_tokens.artifact_claim(token, ROOT, deployment=DEPLOYMENT, delivery=delivery, now=1_000)


@pytest.mark.parametrize(("extra", "derivative"), [
    ({}, {}),
    ({"region": [0, 0.25, 0.5, 0.75]}, {"region": [0.0, 0.25, 0.5, 0.75]}),
    ({"rotation": 270}, {"rotation": 270}),
    ({"range": [0, 10]}, {"range": [0.0, 10.0]}),
    ({"tile": {"side": 512, "col": 3, "row": 0}, "rotation": 90},
     {"tile": {"side": 512, "col": 3, "row": 0}, "rotation": 90}),
])
def test_checker_accepts_each_validated_key(extra, derivative):
    descriptor, _who, _exp, checked = _check(_grant(extra))
    assert descriptor == DESCRIPTOR
    assert checked == derivative


@pytest.mark.parametrize("extra", [
    # Conflicting combinations.
    {"tile": {"side": 512, "col": 0, "row": 0}, "region": [0, 0, 0.5, 0.5]},
    {"region": [0, 0, 0.5, 0.5], "range": [0, 10]},
    # An unknown key, including one a later change may add.
    {"page": 2},
    # Values each key refuses.
    {"rotation": 45}, {"rotation": 360}, {"rotation": True}, {"rotation": "90"},
    {"region": [0.5, 0, 0.75, 1]}, {"region": ["0", 0, 1, 1]}, {"region": [0, 0, 1]},
    {"tile": {"side": 0, "col": 0, "row": 0}}, {"tile": {"side": 512, "col": -1, "row": 0}},
    {"tile": {"side": 512, "col": 0}}, {"tile": {"side": 512, "col": 0, "row": 0, "page": 1}},
    {"tile": {"side": 512.0, "col": 0, "row": 0}},
])
def test_checker_refuses_conflicts_unknown_keys_and_bad_values(extra):
    assert _check(_grant(extra)) is None


@pytest.mark.parametrize("extra", [{"region": [0, 0, 0.5, 0.5]}, {"rotation": 90},
                                   {"tile": {"side": 512, "col": 0, "row": 0}}, {"range": [0, 10]}])
def test_checker_refuses_any_optional_key_on_a_native_claim(extra):
    native = upload_tokens.ARTIFACT_NATIVE
    assert _check(_grant({}, delivery=native), delivery=native) is not None
    assert _check(_grant(extra, delivery=native), delivery=native) is None


def _stored_original(vault, monkeypatch):
    from test_upload_endpoint import _client

    from evermatter import commands
    from evermatter.governance.principal import owner_principal, request_scope

    client = _client(vault, monkeypatch, EVERMATTER_UPLOAD_TOKEN="transport-secret",
                     EVERMATTER_JWT_SIGNING_KEY=ROOT, EVERMATTER_BASE_URL="https://archive.example")
    original = b"\x89PNG\r\n\x1a\nsynthetic"
    stored = client.post(
        "/upload", files={"file": ("scan.png", original, "image/png")},
        data={"scope": "Archive", "category": "Records"}, headers={"authorization": "Bearer transport-secret"},
    ).json()
    with request_scope(owner_principal(surface="mcp")):
        handoff = commands.op_transfer_artifact(vault, operation="download", artifact=stored["path"])
    return client, original, handoff


def test_https_route_never_sends_the_whole_file_for_a_region_claim(vault, monkeypatch):
    """A region claim names a cut of the original; a route that fell back to the whole file would hand a link
    for one box the entire original. Here the original does not decode, so there is no box to send either."""
    from evermatter.governance.principal import owner_principal

    client, original, handoff = _stored_original(vault, monkeypatch)
    issuer = replace(owner_principal(surface="mcp"), administrative_ingress=False)
    whole = _grant({}, principal=issuer, descriptor=handoff["artifact"],
                   deployment=artifact_recovery.deployment(vault))
    region = _grant({"region": [0, 0, 0.5, 0.5]}, principal=issuer, descriptor=handoff["artifact"],
                    deployment=artifact_recovery.deployment(vault))

    served = client.get("/download", params={"grant": whole})
    assert served.status_code == 200 and served.content == original
    refused = client.get("/download", params={"grant": region})
    assert refused.status_code in (404, 422)
    assert original not in refused.content
    assert "content-disposition" not in refused.headers


@pytest.mark.parametrize("extra", [{"region": [0, 0, 0.5, 0.5]}, {"tile": {"side": 512, "col": 0, "row": 0}}])
def test_native_route_sends_no_bytes_for_a_derivative_claim(vault, monkeypatch, extra):
    import base64

    from fastmcp import Client
    from mcp.shared.exceptions import MCPError

    from evermatter.governance.principal import owner_principal

    client, original, handoff = _stored_original(vault, monkeypatch)

    async def read():
        async with Client(client.app.state.fastmcp_server) as mcp:
            listed = await mcp.call_tool("download_files", {"pages": [handoff["artifact"]["path"]]})
            uri = listed.structured_content["artifacts"][0]["deliveries"]["native_resource"]["uri"]
            issuer = artifact_recovery.native_principal(vault, uri, owner_principal(surface="mcp"))
            derivative = artifact_recovery.RESOURCE_PREFIX + _grant(
                extra, delivery=upload_tokens.ARTIFACT_NATIVE, principal=issuer, descriptor=handoff["artifact"],
                deployment=artifact_recovery.deployment(vault))
            whole = await mcp.read_resource(uri)
            assert base64.b64decode(whole[0].blob) == original
            with pytest.raises(MCPError):
                await mcp.read_resource(derivative)

    asyncio.run(read())
    assert hashlib.sha256((vault / handoff["artifact"]["path"]).read_bytes()).hexdigest() == handoff["artifact"]["sha256"]

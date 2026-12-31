"""Every REST reply is one that `/api/openapi.json` describes, the refusals too: a client is generated from that document."""

from __future__ import annotations

import json
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from starlette.testclient import TestClient

from evermatter import server

KEY = {"Authorization": "Bearer reply-test-key"}
WRONG = "no-such-value"
KEPT_FIELDS = {"fate", "kept", "kept_diagnostics", "kept_lead"}


@pytest.fixture
def rest(vault, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", KEY["Authorization"].removeprefix("Bearer "))
    mcp = server.build_server(require_auth=False)
    return TestClient(mcp.http_app(middleware=server.http_middleware(mcp)), headers=KEY)


def mismatches(document: dict, route: str, status: int, reply: Any) -> list[str]:
    """What a client that trusts DOCUMENT cannot read in the STATUS REPLY of ROUTE."""
    described = document["paths"][route]["post"]["responses"].get(str(status))
    if described is None:
        return [f"status {status} is not described"]
    if "content" not in described:
        return []
    schema = {**described["content"]["application/json"]["schema"], "components": document["components"]}
    return [f"{error.json_path}: {error.message[:300]}" for error in Draft202012Validator(schema).iter_errors(reply)]


def wrong_requests(schema: dict) -> list[dict]:
    """Requests to one route that a careless client sends: nothing, an unknown argument, a value outside the list, a missing page."""
    properties = schema.get("properties", {})
    filled = {name: WRONG for name in schema.get("required", ())}
    rows = [{}, {**filled, "no_such_argument": 1}, filled]
    rows += [{**filled, name: WRONG} for name, shape in properties.items() if "enum" in shape]
    rows += [{**filled, name: f"Knowledge Base/Notes/Insights/{WRONG}.md"} for name in ("path", "ref") if name in properties]
    return [row for at, row in enumerate(rows) if row not in rows[:at]]


@pytest.mark.parametrize("kept_rows", ["64", "1"], ids=["the input is kept", "no room to keep the input"])
def test_a_refused_request_gets_a_reply_that_the_document_describes(
    rest: TestClient, monkeypatch: pytest.MonkeyPatch, kept_rows: str
) -> None:
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", kept_rows)
    document = rest.get("/api/openapi.json").json()
    described = document["components"]["schemas"]["Error"]["properties"]
    found: dict[str, list[str]] = {}
    kept: set[type] = set()
    for route, path in document["paths"].items():
        for body in wrong_requests(path["post"]["requestBody"]["content"]["application/json"]["schema"]):
            reply = rest.post(route, json=body)
            error = reply.json().get("error")
            error = error if isinstance(error, dict) else {}
            kept |= {type(error["kept"])} if "kept" in error else set()
            unnamed = [f"{name} is not described" for name in KEPT_FIELDS & set(error) - set(described)]
            for wrong in unnamed + mismatches(document, route, reply.status_code, reply.json()):
                found.setdefault(wrong, []).append(f"{route} {json.dumps(body)}")
    assert not found, "\n".join(f"{wrong}\n    {len(calls)} calls, such as {calls[0]}" for wrong, calls in found.items())
    assert (str if kept_rows == "1" else dict) in kept, "no refusal of this run reached the case that it is about"

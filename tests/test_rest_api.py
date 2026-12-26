"""Personal REST facade (/api/*) — auth matrix + leaf round-trips.

Drives the real FastMCP ASGI app via Starlette's sync TestClient (no live server,
no torch: ask_memory runs find in keyword mode). `load_dotenv` is neutralized and ambient env
is cleared so the repo `.env` / dev shell can't clobber the per-test fixture vault.
"""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from evermatter import commands, semantic_index, server
from evermatter import find as find_module


def _client(vault, monkeypatch: pytest.MonkeyPatch, **env: str) -> TestClient:
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    for leaky in (
        "EVERMATTER_REST_API_KEY", "EVERMATTER_UPLOAD_TOKEN",
        "EVERMATTER_CF_ACCESS_TEAM_DOMAIN", "EVERMATTER_CF_ACCESS_AUD",
    ):
        monkeypatch.delenv(leaky, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    mcp = server.build_server(require_auth=False)
    return TestClient(mcp.http_app(middleware=server.http_middleware(mcp)))


def test_rest_disabled_without_key(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch)  # no EVERMATTER_REST_API_KEY
    r = client.post("/api/ask_memory", json={"query": "metabolism", "mode": "keyword", "detail": "full"})
    assert r.status_code == 503, r.text
    assert r.json() == {
        "success": False,
        "error": {
            "code": "REST_DISABLED",
            "message": "REST API is off: set EVERMATTER_REST_API_KEY to enable the /api/* facade",
            "remediation": None,
        },
    }


def test_rest_wrong_key_unauthorized(vault, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A refused key used to leave only the access log's 401; the server log now says a key was refused."""
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    with caplog.at_level("INFO", logger="evermatter.server_rest"):
        r = client.post(
            "/api/ask_memory",
            json={"query": "metabolism", "mode": "keyword", "detail": "full"},
            headers={"Authorization": "Bearer wrong-key-text"},
        )
    assert r.status_code == 401, r.text
    assert "event=rest_key_presented outcome=rejected" in caplog.messages
    assert "wrong-key-text" not in caplog.text


def test_rest_refused_access_assertion_is_logged_as_rejected(
    vault, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Defect: a refused Cloudflare Access assertion sent without a bearer key was logged as no credential at all."""
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret",
                     EVERMATTER_CF_ACCESS_TEAM_DOMAIN="fixture.invalid", EVERMATTER_CF_ACCESS_AUD="fixture-aud")
    with caplog.at_level("INFO", logger="evermatter.server_rest"):
        r = client.post(
            "/api/ask_memory",
            json={"query": "metabolism", "mode": "keyword", "detail": "full"},
            headers={"Cf-Access-Jwt-Assertion": "refused-assertion-text"},
        )
    assert r.status_code == 401, r.text
    assert "event=rest_key_presented outcome=rejected" in caplog.messages
    assert "refused-assertion-text" not in caplog.text


def test_rest_missing_key_unauthorized(vault, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    with caplog.at_level("INFO", logger="evermatter.server_rest"):
        r = client.post("/api/ask_memory", json={"query": "metabolism", "mode": "keyword", "detail": "full"})
    assert r.status_code == 401, r.text
    assert "event=rest_key_presented outcome=missing" in caplog.messages


def test_rest_ask_memory_roundtrip_matches_leaf_shape(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    r = client.post(
        "/api/ask_memory",
        json={"query": "metabolism", "mode": "keyword", "detail": "full"},
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["success"] is True
    # The fixture vault holds uncompiled Sources, so the session's first recall carries the
    # due-state block and the hits arrive in the recall envelope.
    data = payload["data"]["hits"]
    assert isinstance(data, list)
    # Same hit shape as the product `ask_memory` tool, wrapped in the shared envelope.
    find_module.clear_cache()
    # The reply keeps one identifier per hit (`path`) and no scope label.
    dropped = {"ref", "scope", "parent_ref"}
    expected = [
        {key: value for key, value in h.as_dict().items() if key not in dropped}
        for h in find_module.find(vault, query="metabolism", mode="keyword")
    ]
    assert data == expected
    assert data, "keyword ask_memory for 'metabolism' should surface fixture notes"
    assert {"path", "title", "type"} <= set(data[0].keys())


def test_rest_minted_rest_scoped_token_authorizes(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import upload_tokens

    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    token = upload_tokens.mint("sekret", scope="rest")
    r = client.post(
        "/api/ask_memory",
        json={"query": "metabolism", "mode": "keyword", "detail": "full"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text


def test_rest_upload_scoped_token_does_not_authorize_rest(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import upload_tokens

    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    token = upload_tokens.mint("sekret", scope="upload")  # wrong scope
    r = client.post(
        "/api/ask_memory",
        json={"query": "x", "mode": "keyword"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 401, r.text


def test_rest_read_memory_roundtrip(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    r = client.post(
        "/api/read_memory",
        json={"path": "Notes/Insights/progressive-disclosure-without-mode-fragmentation"},
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 200, r.text
    body = r.json()["data"]
    assert body["frontmatter"]["type"] == "insight"
    assert "Progressive disclosure" in body["body"]
    assert "links" not in body  # links default off


def test_rest_read_memory_resolves_exact_semantic_unit(
    vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    rel = "Knowledge Base/Notes/Insights/rest-exact-unit.md"
    (vault / rel).write_text(
        "---\n"
        "type: insight\n"
        "exomem_id: 12345678-1234-5678-1234-567812345678\n"
        "title: REST exact unit\n"
        "status: active\n"
        "updated: 2026-07-16\n"
        "---\n\n"
        "- [config] REST can read this unit ^rest-unit\n",
        encoding="utf-8",
    )
    state = semantic_index.current_parent_index_state(vault, rel)
    unit_ref = state.document.units[0].unit_ref
    assert unit_ref is not None
    expected = commands.op_read_memory(vault, path=rel, unit_ref=unit_ref)
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")

    response = client.post(
        "/api/read_memory",
        json={"path": rel, "unit_ref": unit_ref},
        headers={"Authorization": "Bearer sekret"},
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data == expected
    assert data["status"] == "found"
    assert data["unit"]["unit_ref"] == unit_ref
    assert data["unit"]["content"] == "REST can read this unit"


def test_rest_read_memory_not_found(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    r = client.post(
        "/api/read_memory",
        json={"path": "Notes/Insights/does-not-exist"},
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 404, r.text


def test_rest_page_closed_before_release_is_not_found(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter.governance import egress, principal

    caller = principal.resolve_rest_principal("cf-access:fixture")
    monkeypatch.setattr(principal, "resolve_rest_principal", lambda scope: caller)
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="fixture")
    path = "Notes/Insights/progressive-disclosure-without-mode-fragmentation.md"
    original = egress.annotate_page
    reached = False

    def close(root, page, **kwargs):
        nonlocal reached
        reached = True
        assert egress.content_permits(root, page["path"], caller)
        (root / "Knowledge Base/_access.yaml").write_text(f"excluded: [{path}]\n")
        return original(root, page, **kwargs)

    monkeypatch.setattr(egress, "annotate_page", close)
    response = client.post("/api/read_memory", json={"path": path}, headers={"Authorization": "Bearer fixture"})
    assert reached, response.text
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_rest_remember_write_roundtrip(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    r = client.post(
        "/api/remember",
        json={
            "note_type": "insight",
            "title": "REST facade is scriptable",
            "content": "# REST facade is scriptable\n\n## Claim\n\nScripts can write to the KB over HTTP.\n",
            "status": "draft",
        },
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 200, r.text
    written = vault / r.json()["data"]["path"]
    assert written.exists()
    assert "scriptable" in written.read_text(encoding="utf-8")


def test_rest_remember_validation_error_is_400(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    r = client.post(
        "/api/remember",
        json={"note_type": "research-note", "title": "no project", "content": "x"},
        headers={"Authorization": "Bearer sekret"},
    )
    assert r.status_code == 400, r.text
    payload = r.json()
    assert payload["success"] is False
    assert payload["error"]["code"] == "INVALID_NOTE"
    assert payload["error"]["message"]


def test_rest_malformed_body_is_400(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    r = client.post(
        "/api/ask_memory",
        content=b"[1, 2, 3]",  # valid JSON but not an object
        headers={"Authorization": "Bearer sekret", "Content-Type": "application/json"},
    )
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "INVALID_BODY"


def test_rest_openapi_self_doc(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="sekret")
    r = client.get("/api/openapi.json")
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["openapi"].startswith("3.1")
    assert "/api/search_memory" in doc["paths"] and "/api/create_note" in doc["paths"]


def test_rest_openapi_disabled_without_key(vault, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(vault, monkeypatch)
    r = client.get("/api/openapi.json")
    assert r.status_code == 503, r.text


@pytest.mark.usefixtures("anchors_packet")  # tests the rollback packet; maps is the default
def test_rest_command_timer_covers_response_construction_and_ingress_exclusions(
    vault, monkeypatch
) -> None:
    import time

    from evermatter import latency_watch, server_rest

    watch = latency_watch.Watch(started_at=time.time() - 601)
    monkeypatch.setattr(latency_watch, "_WATCH", watch)
    original_render = server_rest.RestJSONResponse.render

    def delayed_render(self, content):
        time.sleep(0.015)
        return original_render(self, content)

    monkeypatch.setattr(server_rest.RestJSONResponse, "render", delayed_render)
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="service-key")
    headers = {"Authorization": "Bearer service-key"}
    successful = client.post("/api/activate_context", json={"turn": " "}, headers=headers)
    assert successful.status_code == 200
    refused = client.post(
        "/api/activate_context", json={"turn": " ", "max_chars": "invalid"}, headers=headers
    )
    assert refused.status_code == 400
    unauthorized = client.post("/api/activate_context", json={"turn": " "})
    assert unauthorized.status_code == 401
    rows = watch.verdicts()
    command = next(row for row in rows if row["surface"] == "rest")
    leaf = next(row for row in rows if row["surface"] == "activation")
    assert command["observed"] == 3 and command["samples"] == 2
    assert command["refusals"] == 2 and command["excluded"] == 1
    assert command["p50_ms"] >= 15
    assert leaf["observed"] == 1 and leaf["abstentions"] == 1


@pytest.mark.parametrize("access_log", [True, False])
def test_rest_activation_identifies_only_a_matching_http_observation(vault, monkeypatch, tmp_path, access_log):
    from evermatter import query_log

    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("EVERMATTER_DISABLE_ACCESS_LOG", "0" if access_log else "1")
    monkeypatch.setattr(query_log, "_disabled", lambda: False)
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="service-key")
    headers = {"Authorization": "Bearer service-key"}
    if not access_log:
        headers["x-exomem-request-id"] = "11111111-1111-4111-8111-111111111111"
    response = client.post("/api/recall_context", json={"turn": " "}, headers=headers)
    assert response.status_code == 200
    [activation] = (tmp_path / "activations.jsonl").read_text(encoding="utf-8").splitlines()
    expected = response.headers["x-exomem-request-id"] if access_log else None
    assert json.loads(activation)["request_id"] == expected


@pytest.mark.usefixtures("anchors_packet")  # tests the rollback packet; maps is the default
def test_rest_observation_failure_preserves_the_response(vault, monkeypatch) -> None:
    from evermatter import latency_watch

    def broken(**kwargs):
        raise RuntimeError("observation unavailable")

    monkeypatch.setattr(latency_watch, "observe", broken)
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="service-key")
    response = client.post(
        "/api/activate_context", json={"turn": " "}, headers={"Authorization": "Bearer service-key"}
    )
    assert response.status_code == 200
    assert response.json()["data"]["abstained"] is True
    assert latency_watch.current().failures >= 1

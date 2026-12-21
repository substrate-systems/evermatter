"""A person opens an image view's box link and receives that box of the original as an exact PNG.

Every test reads a generated image through the served `media.image` call and fetches its link from the served
`/download` route, as a person's browser would.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from test_image_view import _call, _gradient, _noise_png, _serve, _upload, _upright

from evermatter import artifact_recovery, download_links, image_view, upload_tokens

# Runs in CI's frame-codecs step, the job that installs the pixel decoders.
pytestmark = [pytest.mark.frame_codecs, pytest.mark.usefixtures("lineage_read_time")]
pytest.importorskip("PIL")

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@pytest.fixture
def served(vault, monkeypatch, tmp_path):
    # Small limits stand in for a client's, so a generated image of a few hundred pixels has several tiles.
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_INLINE_MAX_BYTES", "200000")
    monkeypatch.setenv("EVERMATTER_IMAGE_VIEW_MAX_CALL_BYTES", "600000")
    return _serve(monkeypatch, tmp_path)


def _fetch(client, link: str):
    return client.get("/download", params={"grant": parse_qs(urlsplit(link).query)["grant"][0]})


def _full_grant(link: str) -> str:
    """The signed grant a short link names, so a test can present or alter the grant itself."""
    return download_links.expand(parse_qs(urlsplit(link).query)["grant"][0])


def _claim(grant: str) -> tuple[int, dict]:
    _version, expires, claim, _signature = grant.split(".")
    return int(expires), json.loads(bytes.fromhex(claim))


def _expected(original: bytes, box: list[int], rotation: int):
    """The upright decode cut to `box` and turned clockwise: what an exact derivative must hold."""
    from PIL import Image

    left, top, width, height = box
    cut = _upright(original).crop((left, top, left + width, top + height))
    turn = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
    return cut.transpose(turn[rotation]) if rotation else cut


def _turn(rotate: int) -> dict:
    return {"rotate": rotate} if rotate else {}


def _region_view(mcp, client, *, rotate: int = 90):
    original = _gradient(300, 200, orientation=6)
    path = _upload(client, "IMG_0101.png", original, "image/png")
    [entry] = _call(mcp, {"kind": "image", "path": path, "region": [0.1, 0.2, 0.5, 0.4], **_turn(rotate)}
                    ).structured_content["images"]
    return original, path, entry


def _tile_view(mcp, client, *, rotate: int = 270):
    original = _noise_png(600, 400, orientation=6)
    path = _upload(client, "IMG_0102.png", original, "image/png")
    [entry] = _call(mcp, {"kind": "image", "path": path, "tile": [[1, 1]], **_turn(rotate)}
                    ).structured_content["images"]
    return original, path, entry


def _wide_region_view(mcp, client):
    from PIL import Image

    # This rectangle fits the decoder and PNG budgets even though its long side exceeds a square tile.
    scan = Image.new("RGBA", (16_000, 80), (155, 71, 20, 200))
    scan.paste((50, 210, 111, 255), (7_500, 10, 15_950, 70))
    out = io.BytesIO()
    scan.save(out, format="PNG")
    original = out.getvalue()
    path = _upload(client, "scan.png", original, "image/png")
    [entry] = _call(mcp, {"kind": "image", "path": path, "max_side": 512,
                        "region": [0.025, 0, 0.95, 1], "rotate": 90}).structured_content["images"]
    return original, path, entry


@pytest.mark.parametrize("view", [_region_view, _tile_view, _wide_region_view], ids=["region", "tile", "wide-region"])
def test_a_box_link_returns_the_exact_pixels_of_its_box(served, view):
    """The change's proof: a person who opens a region or tile link gets that box of the original, pixel for pixel,
    with what it is of. A link that served the whole file, another box, a resampled cut or an unturned one fails."""
    from PIL import Image

    mcp, client = served
    original, path, entry = view(mcp, client)

    assert 0 < entry["box_link_valid_for_seconds"] <= 900
    response = _fetch(client, entry["box_link"])

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/png"
    served_image = Image.open(io.BytesIO(response.content))
    expected = _expected(original, entry["source_box"], entry["rotation"])
    assert served_image.size == expected.size and served_image.mode == expected.mode
    assert served_image.tobytes() == expected.tobytes()
    digest = base64.b64encode(hashlib.sha256(response.content).digest()).decode()
    assert response.headers["repr-digest"] == f"sha-256=:{digest}:"
    assert response.headers["x-exomem-original-sha256"] == hashlib.sha256(original).hexdigest() == entry["original_sha256"]
    assert response.headers["x-exomem-source-box"] == ",".join(str(value) for value in entry["source_box"])
    assert response.headers["x-exomem-rotation"] == str(entry["rotation"]) and entry["rotation"] != 0
    assert response.headers["x-exomem-scale"] == "1" and response.headers["x-exomem-lossy"] == "false"
    assert response.headers["x-exomem-encoder"].endswith(" PNG")
    assert response.headers["x-exomem-decoder"] == entry["decoder"]
    # A client that reads the renamed spelling gets the same identity.
    assert response.headers["x-evermatter-original-sha256"] == response.headers["x-exomem-original-sha256"]
    assert response.headers["x-evermatter-source-box"] == response.headers["x-exomem-source-box"]
    assert response.headers["content-disposition"].startswith("inline;")
    # A view of the whole image keeps the original's own link: no box link names it.
    [whole] = _call(mcp, {"kind": "image", "path": path}).structured_content["images"]
    assert "box_link" not in whole


@pytest.mark.usefixtures("owner_scope")
def test_saving_the_downloaded_png_uses_the_render_from_the_link(served, vault, source_schema, tmp_path, monkeypatch):
    """The inline region was a JPEG. Only the download rendered the PNG whose bytes the caller returns."""
    from test_image_view import _save_panel

    from evermatter import source_imports

    mcp, client = served
    original, path, entry = _region_view(mcp, client)
    assert entry["lossy"]
    response = _fetch(client, entry["box_link"])
    assert response.status_code == 200
    stored = _save_panel(vault, source_schema, tmp_path, monkeypatch, response.content, entry["derivative"])
    [receipt] = source_imports.receipt_root(vault).glob("*.json")
    saved = json.loads(receipt.read_bytes())
    assert saved["page"] == stored["page"]
    assert saved["derivative"]["verdict"] == "verified"
    assert saved["derivative"]["decoder"] == response.headers["x-exomem-decoder"]
    assert (vault / path).read_bytes() == original


@pytest.mark.parametrize("view", [_region_view, _tile_view], ids=["region", "tile"])
def test_an_older_checker_refuses_a_box_link_without_sending_bytes(served, monkeypatch, view):
    """Version skew: a server whose checker predates the link's key must refuse it, never fall back to the whole
    original. A checker that ignored an unknown key would send the whole file to a link meant for one box."""
    mcp, client = served
    # Unturned, so the box key is the grant's only key: a lenient checker that dropped it would read a whole-file
    # grant, where a leftover rotation would still be refused for naming no box.
    original, _path, entry = view(mcp, client, rotate=0)
    key = "tile" if "tile" in entry else "region"
    older = {name: value for name, value in upload_tokens.DERIVATIVE_KEYS.items() if name != key}
    monkeypatch.setattr(upload_tokens, "DERIVATIVE_KEYS", older)

    response = _fetch(client, entry["box_link"])

    assert response.status_code == 404
    assert response.json()["code"] == "ORIGINAL_UNAVAILABLE"
    assert PNG_SIGNATURE not in response.content and original not in response.content


@pytest.mark.parametrize("held", ["download slots", "decode slot"])
def test_a_busy_server_answers_a_box_link_with_retry_after(served, monkeypatch, held):
    """A link opened while every download slot, or the decode slot, is taken works seconds later: the person's
    browser must be told to retry, not that the image is unavailable."""
    mcp, client = served
    _original, _path, entry = _region_view(mcp, client)
    if held == "decode slot":
        # The decode waits for the slot until the request's deadline: half a second past the delivery reserve.
        monkeypatch.setenv("EVERMATTER_MCP_REQUEST_BUDGET_SECONDS", "5.5")
        taken = [image_view._DECODE]
    else:
        taken = [artifact_recovery._SLOTS, artifact_recovery._SLOTS]
    for slot in taken:
        assert slot.acquire(blocking=False)
    try:
        response = _fetch(client, entry["box_link"])
    finally:
        for slot in taken:
            slot.release()

    assert response.status_code == 503 and response.headers["retry-after"] == "5"
    assert response.json()["code"] == "ORIGINAL_BUSY" and PNG_SIGNATURE not in response.content
    assert _fetch(client, entry["box_link"]).status_code == 200


@pytest.mark.parametrize("expired", [True, False], ids=["before-decode", "running-child"])
def test_a_box_link_deadline_releases_capacity(served, monkeypatch, expired):
    from evermatter import request_budget

    mcp, client = served
    original, _, entry = _region_view(mcp, client)
    children = []
    decode = image_view._decode_in_child

    def wait_in_child(*args, **kwargs):
        def start(_argv, **options):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], **options)
            children.append(child)
            return child

        return decode(*args, **kwargs, start_process=start)

    with monkeypatch.context() as limited:
        limited.setattr(image_view, "_decode_in_child", wait_in_child)
        limited.setattr(artifact_recovery, "request_deadline", lambda: (
            time.monotonic() + request_budget.DELIVERY_RESERVE_SECONDS + (-1 if expired else 2)
        ))
        response = _fetch(client, entry["box_link"])

    assert response.status_code == 503 and response.headers["retry-after"] == "5"
    assert original not in response.content and PNG_SIGNATURE not in response.content
    if expired:
        assert not children
    else:
        [child] = children
        child.wait(timeout=2)
    assert _fetch(client, entry["box_link"]).status_code == 200


@pytest.mark.parametrize("end", ["complete", "disconnect", "deadline"])
def test_a_box_link_holds_capacity_under_transport_backpressure(served, end, monkeypatch):
    from evermatter import request_budget

    mcp, client = served
    _, _, entry = _tile_view(mcp, client)
    grant = parse_qs(urlsplit(entry["box_link"]).query)["grant"][0]
    expected = _fetch(client, entry["box_link"]).content
    slots = artifact_recovery._SLOTS
    if end == "deadline":
        monkeypatch.setattr(artifact_recovery, "request_deadline",
                            lambda: time.monotonic() + request_budget.DELIVERY_RESERVE_SECONDS + 3)

    async def deliver():
        paused, ready, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
        wire = bytearray()
        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "scheme": "http", "http_version": "1.1", "method": "GET",
            "path": "/download", "query_string": f"grant={grant}".encode(), "headers": [],
        }

        async def receive():
            await closed.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                assert message["status"] == 200
                return
            if wire:
                # The transport accepts one chunk, then stops accepting more until the client reads.
                paused.set()
                await ready.wait()
            wire.extend(message.get("body", b""))

        app = mcp.http_app()

        async def open_download():
            if end == "deadline":
                with pytest.raises(TimeoutError):
                    await app(scope, receive, send)
            else:
                await app(scope, receive, send)

        async with asyncio.TaskGroup() as group:
            response = group.create_task(open_download())
            await asyncio.wait_for(paused.wait(), timeout=8)
            available = slots.acquire(blocking=False)
            if available:
                slots.release()
            assert not available
            first = bytes(wire)
            assert 0 < len(first) < len(expected) and expected.startswith(first)
            if end != "deadline":
                (closed if end == "disconnect" else ready).set()
            await asyncio.wait_for(response, timeout=request_budget.DELIVERY_RESERVE_SECONDS + 6)
        assert wire == (expected if end == "complete" else first)

    assert slots.acquire(blocking=False)
    try:
        asyncio.run(deliver())
        assert slots.acquire(blocking=False)
        slots.release()
    finally:
        slots.release()


def test_an_omitted_tile_does_not_evict_a_previous_box_link(served, monkeypatch):
    from evermatter import commands

    mcp, client = served
    _, path, original_entry = _region_view(mcp, client)
    monkeypatch.setattr(download_links, "_MAX_LINKS", 2)
    fit = commands._fit_reply_text

    def fit_small_reply(result, entries, _call_bytes):
        assert len(entries) == 2 and all(entry.get("box_link") for entry in entries)
        # Constrain the final reply after decoding both tiles, as repeated readings can.
        return fit(result, entries, 0)

    monkeypatch.setattr(commands, "_fit_reply_text", fit_small_reply)
    result = _call(mcp, {"kind": "image", "path": path, "tile": [[1, 1], [1, 2]], "tile_side": 128})
    [visible] = result.structured_content["images"]
    assert result.structured_content["tiles_not_shown"]
    assert _fetch(client, visible["box_link"]).status_code == 200
    assert _fetch(client, original_entry["box_link"]).status_code == 200


def test_a_revoked_pixel_release_stops_inline_and_previously_issued_box_views(served, monkeypatch):
    from evermatter.governance import raw_protection

    mcp, client = served
    _, path, entry = _region_view(mcp, client)
    permits = raw_protection.permits

    def deny_pixels(root, selected, who, **options):
        if selected == path and options.get("derived"):
            return False
        return permits(root, selected, who, **options)

    monkeypatch.setattr(raw_protection, "permits", deny_pixels)
    response = _fetch(client, entry["box_link"])
    assert response.status_code == 404 and PNG_SIGNATURE not in response.content
    refused = _call(mcp, {"kind": "image", "path": path, "region": [0.1, 0.2, 0.5, 0.4]})
    assert refused.structured_content["error"]["code"] == "ORIGINAL_UNAVAILABLE"
    assert all(content.type != "image" for content in refused.content)


@pytest.mark.parametrize("revoked", [True, False], ids=["revoked", "disk-full"])
def test_a_box_link_refuses_when_restore_is_unavailable(served, vault, monkeypatch, revoked):
    from dataclasses import replace

    from evermatter import disk_report, media_store, media_worker
    from evermatter.governance import egress, principal

    mcp, client = served
    _, path, entry = _region_view(mcp, client)
    allowed = egress.release_allows_download
    descriptor, who, _, derivative = artifact_recovery.pixel_claim(vault, _full_grant(entry["box_link"]))
    if not revoked:
        who = replace(who, audience_id=principal.normalize_audience(subject="reader", issuer="test"))
    grant, _ = upload_tokens.mint_artifact(
        artifact_recovery.signing_root(), who, descriptor, deployment=artifact_recovery.deployment(vault),
        delivery=upload_tokens.ARTIFACT_HTTPS, derivative=derivative,
    )

    def restore(*_args, **_kwargs):
        assert not revoked, "a revoked link reached the media store"
        raise disk_report.SpaceRefusal(vault, free=3000, floor=10000, size=600, needed=600, reserved=0, hydration=True)

    monkeypatch.setattr(egress, "release_allows_download", lambda root, selected, **kwargs: (
        (not revoked or path != selected) and allowed(root, selected, **kwargs)
    ))
    monkeypatch.setattr(media_store, "open_original", restore)
    monkeypatch.setattr(disk_report, "refusal_facts", lambda _vault: pytest.fail("download probed coverage"))
    with media_worker._supervising(vault):
        response = client.get("/download", params={"grant": grant})
        eviction = media_worker._eviction_request(vault)
        if eviction is not None:
            media_worker._settle_eviction(vault, eviction, reached=True)

    assert response.status_code == (404 if revoked else 503)
    assert response.json()["code"] == ("ORIGINAL_UNAVAILABLE" if revoked else "MEDIA_SPACE_BUSY")
    if revoked:
        assert eviction is None
    else:
        assert "ask the vault's owner to free disk space" in response.json()["reason"]
        assert "retry-after" not in response.headers
        assert eviction is not None and eviction.free_target == 10600


@pytest.mark.parametrize("expire", [False, True], ids=["live-link", "expires-during-notice"])
def test_a_box_link_answers_a_read_only_vault_s_deferred_restore_as_the_whole_file_link_does(
    served, vault, monkeypatch, expire,
):
    """A read-only vault defers the restore of an evicted original: every download link of it must say so with
    409, not claim the original is gone."""
    from contextlib import contextmanager

    from evermatter import commands, media_store
    from evermatter.governance.principal import owner_principal, request_scope

    mcp, client = served
    _, path, entry = _region_view(mcp, client)
    with request_scope(owner_principal(surface="mcp")):
        whole = commands.op_transfer_artifact(vault, operation="download", artifact=path)["deliveries"]["https"]["url"]
    notice = media_store.MediaStoreError(media_store.RESTORE_READ_ONLY_CODE, "This vault is read-only.")

    @contextmanager
    def deferred(*_args, **_kwargs):
        def read_notice():
            if expire:
                clock.setattr(upload_tokens.time, "time", lambda: expires_at)
            return notice

        raise artifact_recovery.RecoveryDeferred(read_notice)
        yield

    monkeypatch.setattr(artifact_recovery, "stage", deferred)
    for link in (whole, entry["box_link"]):
        expires_at, _ = _claim(_full_grant(link))
        with monkeypatch.context() as clock:
            response = _fetch(client, link)
        expected = (404, "ORIGINAL_UNAVAILABLE") if expire else (409, media_store.RESTORE_READ_ONLY_CODE)
        assert (response.status_code, response.json()["code"]) == expected
        assert "retry-after" not in response.headers
        assert "content-disposition" not in response.headers


def _tampered_box(grant: str) -> str:
    version, expires, claim, signature = grant.split(".")
    payload = json.loads(bytes.fromhex(claim))
    payload["region"] = [0.0, 0.0, 1.0, 1.0]
    return ".".join((version, expires, json.dumps(payload, sort_keys=True, separators=(",", ":")).encode().hex(), signature))


def _tampered_signature(grant: str) -> str:
    return grant[:-1] + ("0" if grant[-1] != "0" else "1")


def _signed_elsewhere(grant: str) -> str:
    expires, payload = _claim(grant)
    return upload_tokens._signed_artifact("another-authority", payload, delivery=upload_tokens.ARTIFACT_HTTPS, exp=expires)


@pytest.mark.parametrize("tamper", [_tampered_box, _tampered_signature, _signed_elsewhere])
def test_an_altered_box_link_sends_no_pixels(served, tamper):
    """A person who edits a link to widen its box, or a grant signed by another server, must get nothing: a route
    that trusted the box without its signature would cut any part of any original."""
    mcp, client = served
    original, _path, entry = _region_view(mcp, client)
    grant = _full_grant(entry["box_link"])
    assert client.get("/download", params={"grant": grant}).status_code == 200

    response = client.get("/download", params={"grant": tamper(grant)})

    assert response.status_code == 404 and PNG_SIGNATURE not in response.content
    assert original not in response.content


def _resigned(grant: str, change) -> str:
    expires, payload = _claim(grant)
    change(payload)
    return upload_tokens._signed_artifact(
        artifact_recovery.signing_root(), payload, delivery=upload_tokens.ARTIFACT_HTTPS, exp=expires,
    )


@pytest.mark.parametrize(("change", "status"), [
    # A tile is a cell of the whole image's grid, so a region beside it is a grant no minter writes.
    (lambda payload: payload.update(region=[0.0, 0.0, 0.5, 0.5]), 404),
    # A turn alone names no box.
    (lambda payload: payload.pop("tile"), 404),
    # A tile past the edge of the original's grid holds no pixels.
    (lambda payload: payload["tile"].update(col=99), 422),
], ids=["tile with region", "rotation alone", "tile outside the grid"])
def test_a_signed_grant_whose_box_conflicts_sends_no_pixels(served, change, status):
    """Even a grant this server signed sends nothing when its keys do not name one box of the original: a route
    that guessed a box would hand out pixels no view showed."""
    mcp, client = served
    original, _path, entry = _tile_view(mcp, client)

    response = client.get("/download", params={"grant": _resigned(_full_grant(entry["box_link"]), change)})

    assert response.status_code == status, response.text
    assert PNG_SIGNATURE not in response.content and original not in response.content


def test_an_expired_box_link_sends_no_pixels(served, monkeypatch):
    """A link copied into a chat outlives the minutes it was granted for; after that it must not open."""
    mcp, client = served
    _original, _path, entry = _region_view(mcp, client)
    grant = _full_grant(entry["box_link"])
    expires, _payload = _claim(grant)
    monkeypatch.setattr(upload_tokens.time, "time", lambda: expires)

    response = client.get("/download", params={"grant": grant})

    assert response.status_code == 404 and PNG_SIGNATURE not in response.content


def test_a_box_link_does_not_open_another_original_at_its_path(served, vault):
    """The link names one stored version: once other bytes are at its path, a cut of them would be an image the
    person was never shown."""
    mcp, client = served
    _original, path, entry = _region_view(mcp, client)
    (vault / path).write_bytes(_gradient(320, 240))

    response = _fetch(client, entry["box_link"])

    assert response.status_code == 404 and PNG_SIGNATURE not in response.content

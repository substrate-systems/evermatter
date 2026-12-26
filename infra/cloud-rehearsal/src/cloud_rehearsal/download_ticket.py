"""One stored original through the gateway: upload, ticket, four downloads at once, refusals, browser seek, revocation."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
import urllib.parse
from typing import TYPE_CHECKING, Any

from .report import StepFailure
from .substrate import OAUTH_CLIENT_ID, PUBLIC_BASE_URL

if TYPE_CHECKING:
    from .scenarios import Context

SIZE = 12 * 1024 * 1024


def _ok(condition: object, message: str) -> None:
    if not condition:
        raise StepFailure(message)


async def run_download_ticket(ctx: Context) -> dict[str, Any]:
    client = ctx.a.client
    assert client is not None and ctx.a.session is not None
    data = secrets.token_bytes(SIZE)
    digest = hashlib.sha256(data).hexdigest()
    title = f"Buoy readings {secrets.token_hex(4)}"
    evidence: dict[str, Any] = {"bytes": SIZE}

    async def fetch_values() -> dict[str, str]:
        async with client.mcp() as session:
            reply = await session.call("download_files", {"pages": [title]})
        artifacts = reply.structured.get("artifacts") or [{}]
        _ok("fetch" in artifacts[0], f"no fetch in the reply: keys {sorted(artifacts[0])}, error {artifacts[0].get('error')}, code {reply.error_code}")
        evidence["link_present"] = "link" in artifacts[0]
        ctx_link.append(artifacts[0].get("link"))
        return artifacts[0]["fetch"]

    ctx_link: list[str | None] = []
    async with ctx.resolver.async_client(timeout=120.0) as http:
        async with client.mcp() as session:
            handoff = await session.call(
                "save_source", {"title": title, "source_kind": "note", "upload": {"path": "/tmp/buoy.bin", "filename": "buoy.bin"}},
            )
        send = handoff.structured.get("send")
        _ok(isinstance(send, dict), f"save_source gave no send values: {handoff.error_code or sorted(handoff.structured)}")
        started = time.monotonic()
        up = await http.post(send["url"], files={"file": ("buoy.bin", data)}, headers={"authorization": f"Bearer {send['ticket']}"})
        evidence["upload"] = {"status": up.status_code, "seconds": round(time.monotonic() - started, 2)}
        _ok(up.status_code == 201, f"the upload answered {up.status_code}: {up.text[:300]}")

        fetch = await fetch_values()

        async def get(url: str, ticket: str, **headers: str):
            return await http.get(url, headers={"authorization": f"Bearer {ticket}", **headers})

        started = time.monotonic()
        four = await asyncio.gather(*(get(fetch["url"], fetch["ticket"]) for _ in range(4)))
        evidence["four_downloads"] = {
            "statuses": [r.status_code for r in four], "seconds": round(time.monotonic() - started, 2),
            "digests_match": [hashlib.sha256(r.content).hexdigest() == digest for r in four],
        }
        # The media pool may refuse one of several at once; a refusal must be a clean 429 or 503, never a cut file.
        _ok(any(r.status_code == 200 for r in four), f"no download succeeded: {evidence['four_downloads']}")
        for r in four:
            _ok(r.status_code in (200, 429, 503), f"a download answered {r.status_code}: {r.text[:200]}")
            _ok(r.status_code != 200 or hashlib.sha256(r.content).hexdigest() == digest, "a download delivered other bytes")
        again = await get(fetch["url"], fetch["ticket"])
        _ok(again.status_code == 200 and again.content == data, f"the same ticket failed a second time: {again.status_code}")

        forged = fetch["ticket"][:-6] + ("aaaaaa" if fetch["ticket"][-6:] != "aaaaaa" else "bbbbbb")
        refused = {"forged": (await get(fetch["url"], forged)).status_code}
        parts = urllib.parse.urlsplit(fetch["url"])
        other = parts._replace(query=urllib.parse.urlencode({"path": "Knowledge Base/index.md"})).geturl()
        refused["other_file"] = (await get(other, fetch["ticket"])).status_code
        refused["no_ticket"] = (await http.get(fetch["url"])).status_code
        refused["as_mcp_bearer"] = (await http.post(
            f"{parts.scheme}://{parts.netloc}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={"authorization": f"Bearer {fetch['ticket']}", "accept": "application/json, text/event-stream"})).status_code
        evidence["refusals"] = refused
        _ok(all(status in (400, 401, 403, 404) for status in refused.values()), f"a refusal is missing: {refused}")

        # The person's own link, signed in, with a seek.
        link = ctx_link[-1]
        if link:
            async with ctx.resolver.async_client(cookies=ctx.a.session.cookies, follow_redirects=False) as browser:
                first = await browser.get(link)
                hops = [first.status_code]
                target = link
                while first.status_code in (302, 303, 307, 308) and len(hops) < 5:
                    target = urllib.parse.urljoin(target, first.headers["location"])
                    first = await browser.get(target, headers={"range": "bytes=1000000-1999999"})
                    hops.append(first.status_code)
            evidence["browser_seek"] = {"statuses": hops, "bytes": len(first.content), "exact": first.content == data[1_000_000:2_000_000]}
            _ok(first.status_code == 206 and evidence["browser_seek"]["exact"], f"the browser seek failed: {evidence['browser_seek']}")

        tokens = client.storage.tokens
        revoked = await http.post(f"{PUBLIC_BASE_URL}/api/evermatter/oauth/revoke",
                                  data={"token": tokens.refresh_token, "client_id": OAUTH_CLIENT_ID})
        after = (await get(fetch["url"], fetch["ticket"])).status_code
        evidence["after_revocation"] = {"revoke": revoked.status_code, "download": after}
        _ok(revoked.status_code == 200 and after == 401, f"the ticket outlived its login: {evidence['after_revocation']}")
    # Later steps connect again as a new login.
    await client.aclose()
    client.storage.tokens = None
    logs = ctx.stack.k3s.kubectl("logs", "-n", "exomem-cloud", "deployment/exomem-cloud-gateway", "--tail=-1").stdout
    _ok(fetch["ticket"] not in logs and fetch["ticket"].rsplit(":", 1)[-1] not in logs, "the gateway log holds a ticket")
    evidence["ticket_in_gateway_log"] = False
    return evidence

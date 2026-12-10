"""Render the personal confirmation form and read its bounded form payload."""

from __future__ import annotations

import json
from html import escape
from typing import Any
from urllib.parse import parse_qs

from fastmcp.utilities.ui import (
    BUTTON_STYLES,
    DETAILS_STYLES,
    create_page,
    create_secure_html_response,
)
from starlette.requests import Request
from starlette.responses import HTMLResponse

from . import write_intake_settle

PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
# The form holds two opaque tokens. Bound the body before parsing it.
_FORM_BYTES = 512


async def form_fields(request: Request) -> tuple[str, str] | None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if media_type != "application/x-www-form-urlencoded":
        return None
    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > _FORM_BYTES - len(body):
            return None
        body.extend(chunk)
    try:
        form = parse_qs(body.decode("ascii"), strict_parsing=True, max_num_fields=2)
    except ValueError:
        return None
    if set(form) != {"txn_id", "csrf_token"}:
        return None
    return form["txn_id"][0], form["csrf_token"][0]


def page(title: str, message: str, *, status_code: int) -> HTMLResponse:
    content = f'<main class="container"><h1>{escape(title)}</h1><p>{escape(message)}</p></main>'
    return _page(title, content, status_code=status_code)


def review_form(review: dict[str, Any], txn_id: str, csrf_token: str) -> HTMLResponse:
    action = "Dismiss kept save" if review["decision"] == write_intake_settle.DISMISS else (
        "Confirm save landed" if review["outcome"] == write_intake_settle.LANDED
        else "Confirm save did not land"
    )
    arguments = review["arguments"]
    stored = (
        '<details><summary>Stored arguments</summary>'
        f'<pre style="white-space: pre-wrap; overflow-wrap: anywhere">{escape(arguments)}</pre>'
        '</details>'
        if arguments is not None else '<p>Input not kept</p>'
    )
    current = review["target"]
    target_label = "Current target"
    if current is None:
        target = "Unknown"
    else:
        if current["partial"]:
            target_label = "Current target (partial)"
        values = escape(json.dumps(current["values"], indent=2, ensure_ascii=False))
        target = f'<pre style="white-space: pre-wrap; overflow-wrap: anywhere">{values}</pre>'
    title = escape(review["title"] or "Untitled save")
    command = escape(review["command"])
    reason = escape(review["why"])
    content = f"""
    <main class="container">
      <h1>{action}</h1>
      <dl style="text-align: left; overflow-wrap: anywhere">
        <dt>Save</dt><dd>{title}</dd>
        <dt>Command</dt><dd>{command}</dd>
        <dt>Reason</dt><dd>{reason}</dd>
        <dt>{target_label}</dt><dd>{target}</dd>
      </dl>
      {stored}
      <form class="button-group" method="post" action="{write_intake_settle.CONFIRM_PATH}">
        <input type="hidden" name="txn_id" value="{escape(txn_id)}">
        <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
        <button class="btn-primary" type="submit">{action}</button>
      </form>
    </main>
    """
    return _page(action, content, status_code=200)


def _page(title: str, content: str, *, status_code: int) -> HTMLResponse:
    html = create_page(
        content, title=title, additional_styles=BUTTON_STYLES + DETAILS_STYLES,
        csp_policy=(
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'"
        ),
    )
    response = create_secure_html_response(html, status_code=status_code)
    response.headers.update(PRIVATE_HEADERS)
    return response

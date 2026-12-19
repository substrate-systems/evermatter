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
from .source_removal import Review

PRIVATE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
# The form holds two opaque tokens and the number of the chosen button. Bound the body before parsing it.
_FORM_BYTES = 512


async def form_fields(request: Request) -> tuple[str, str, int | None] | None:
    """The form's transaction, its token and the number of the button, for a form with several."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip()
    if media_type != "application/x-www-form-urlencoded":
        return None
    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > _FORM_BYTES - len(body):
            return None
        body.extend(chunk)
    try:
        form = parse_qs(body.decode("ascii"), strict_parsing=True, max_num_fields=3)
        choice = int(form.pop("choice")[0]) if "choice" in form else None
    except ValueError:
        return None
    if set(form) != {"txn_id", "csrf_token"}:
        return None
    return form["txn_id"][0], form["csrf_token"][0], choice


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
      {_form(f'<button class="btn-primary" type="submit">{action}</button>', txn_id, csrf_token)}
    </main>
    """
    return _page(action, content, status_code=200)


def removal_form(review: Review, txn_id: str, csrf_token: str, *, notice: str = "") -> HTMLResponse:
    """The page that shows what the removal of a Source takes, with one button for each thing to confirm."""
    lists = "".join(
        f'<h2 style="font-size: 1rem; margin-top: 1rem">{escape(heading)} ({entries["total"]})</h2>'
        '<ul style="padding-left: 1.25rem">'
        + "".join(f"<li>{escape(entry)}</li>" for entry in entries["first"])
        + (f"<li>and {more} more</li>" if (more := entries["total"] - len(entries["first"])) else "") + "</ul>"
        for heading, entries in review.lists
    )
    buttons = "".join(
        f'<button class="btn-primary" type="submit" name="choice" value="{number}">{escape(option.label)}</button>'
        for number, option in enumerate(review.options)
    )
    content = f"""
    <main class="container">
      <h1>{escape(review.heading)}</h1>
      {f'<p role="alert"><strong>{escape(notice)}</strong></p>' if notice else ""}
      <p>{escape(review.text)}</p>
      <div style="text-align: left; overflow-wrap: anywhere">{lists}</div>
      {_form(buttons, txn_id, csrf_token)}
    </main>
    """
    return _page(review.heading, content, status_code=200)


def _form(buttons: str, txn_id: str, csrf_token: str) -> str:
    return f"""
      <form class="button-group" method="post" action="{write_intake_settle.CONFIRM_PATH}">
        <input type="hidden" name="txn_id" value="{escape(txn_id)}">
        <input type="hidden" name="csrf_token" value="{escape(csrf_token)}">
        {buttons}
      </form>"""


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

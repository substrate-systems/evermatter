"""The byte budget of a flat `query_records` reply, and the pieces that size, bind and fragment a page.

One module owns what the reader, the release step and the tests must agree on: the budget, the way the
final MCP result is counted, the fingerprint a continuation binds to, and the deterministic serialization
a fragmented row is cut from. It imports no governance code, so each layer can import it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import page_ids

if TYPE_CHECKING:
    from .structured_collections import CollectionManifest

#: The most bytes of UTF-8 that the complete MCP tool result of a flat query may take. A local client
#: shows a larger result as a file preview, and a hosted client may use another threshold, so this
#: leaves headroom instead of matching one client.
BUDGET_BYTES = 32 * 1024

#: The only value of `options.detail`: all released columns, exactly.
DETAIL_FULL = "full"

def mcp_bytes(reply: Mapping[str, Any]) -> int:
    """The bytes of the MCP tool result that FastMCP builds from a structured `reply`.

    FastMCP sends the reply twice: as structured content, and as one compact JSON text block that the
    result's own encoding escapes again. This is the one counter that the page budget, the fragment
    slicing and the tests share, so none of them re-derives how the result is serialized.
    """
    from fastmcp.tools.base import ToolResult
    from mcp.types import CallToolResult

    content, structured = ToolResult(structured_content=dict(reply)).to_mcp_result()
    result = CallToolResult(content=content, structuredContent=structured)
    return len(result.model_dump_json(by_alias=True, exclude_none=True).encode("utf-8"))


def copy_cost(value: Any) -> int:
    """The bytes that one JSON value adds to the final result: its structured copy and its escaped text copy.

    Costs add up across the rows of a page, so the page can be sized before any envelope is built.
    `mcp_bytes` of the whole candidate remains the check.
    """
    compact = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return len(compact.encode("utf-8")) + len(json.dumps(compact, ensure_ascii=False)[1:-1].encode("utf-8"))


#: A conservative estimate for the short id and the separators around the field and the row.
ROW_OVERHEAD_BYTES = (
    max(copy_cost({slot: page_ids.part_id("k", "v")}) for slot in page_ids.ROW_ID_SLOTS) - copy_cost({}) + 4
)


#: The bytes that the MCP SDK adds to every tool result for a current client: the server's identity and the
#: result type. The leaf never sees them, so the server reports them once at start (`reserve_result_stamp`).
_result_stamp_bytes = 0


def reserve_result_stamp(stamp: Mapping[str, Any]) -> None:
    """Record the server identity stamp that the MCP SDK adds to each tool result, so a page leaves room for it."""
    from mcp.server.runner import SERVER_INFO_META_KEY

    global _result_stamp_bytes
    added = {"_meta": {SERVER_INFO_META_KEY: stamp}, "resultType": "complete"}
    _result_stamp_bytes = len(json.dumps(added, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def wrapper_reserve() -> int:
    """The bytes that the MCP wrapper adds after the leaf returns: the SDK's stamp, a read view's echo, the `store`
    block, and a cloud gateway's notices."""
    from . import command_surface, reporting_detail, serving_vault
    from .governance import principal, read_view

    # The wrapper adds the `store` block after the leaf, and its counts move between sizing and wrapping, so the
    # page reserves the block's bound. Escaping at most doubles the compact bytes in the text copy.
    reserve = _result_stamp_bytes + 3 * (serving_vault.BLOCK_MAX_BYTES + len('"store":,'))
    # One separator in each copy surrounds the reporting field the MCP result adds after leaf sizing.
    reserve += max(copy_cost({reporting_detail.SETTING: advice}) for advice in reporting_detail.CHOICES.values()) + 2
    if (view := principal.effective_principal().read_view) is not None:
        # The view's echo joins the stamp's `_meta` object: its member and one separator.
        reserve += len(json.dumps({read_view.META_KEY: view}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) - 1
    if (notice := command_surface.gateway_service_notice()) is not None:
        reserve += copy_cost({"service_notice": notice})
    if command_surface.gateway_app_id() is not None:
        from . import cloud_cell, release_notes

        # A notice can be skipped but must fit if the wrapper adds it. A NUL takes the longest JSON escape,
        # including the escaped backslash in the second encoding.
        reserve += copy_cost({"update_notice": {
            "version": release_notes.running_version(), "say": "\0" * cloud_cell.SERVICE_NOTICE_MAX_SAY_CHARS,
        }})
    return reserve


def flat_request(
    *, manifest: CollectionManifest, detail: str | None, view: Any = None, aggregate: Any = None,
    output_format: str | None = None, include_agent_history: bool | None = None, item_key: str | None = None,
) -> PageRequest | None:
    """The page request of a flat structured query on the MCP `query_records` seam, else None.

    Only that seam serves the reply as a final MCP result, so only it carries the byte budget. A saved view,
    an aggregate, an export, a dataset, an agent-history reply and a keyed row with its body keep their
    own answers and caps. The typed v1 query and the timeline answer before the flat query runs.
    """
    from . import command_surface

    if (not command_surface.serves_no_rendered() or view is not None or aggregate is not None
            or output_format is not None or include_agent_history is True or item_key is not None
            or manifest.storage.strategy == "dataset"):
        return None
    return PageRequest(detail=detail)


def max_row_bytes() -> int:
    """The most bytes that one stored row holds: the importer's row bound, which no stored string passes."""
    from .collection_store import importer

    return importer.MAX_ROW_BYTES


def fingerprint(collection_id: str, query: Mapping[str, Any], mode: str) -> str:
    """A fixed-length name for the complete normalized query, its projection mode and its collection.

    A continuation binds to this name instead of the raw query, so a long valid predicate still fits the
    token and the reply. The page size is no part of it: a caller may change `limit` between pages.
    """
    canonical = json.dumps(
        {"collection_id": collection_id, "mode": mode, "query": query},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()[:32]


def serialize_released(value: Any) -> str:
    """The one deterministic text of a released value that its fragments are cut from."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def longest_fit(text: str, start: int, fits: Callable[[str], bool]) -> int:
    """The most characters from `start` that `fits` accepts; 0 when not even one does."""
    low, high = 0, len(text) - start
    while low < high:
        middle = (low + high + 1) // 2
        if fits(text[start:start + middle]):
            low = middle
        else:
            high = middle - 1
    return low


@dataclass(frozen=True, slots=True)
class PageRequest:
    """What a flat structured MCP query asks of its page.

    `measure` returns the bytes of the released reply that a candidate result would produce. The release
    layer supplies it, so the reader sizes pages by the same envelope and checks that it returns.
    """

    detail: str | None = None
    #: Bytes that the MCP wrapper adds after the leaf returns.
    reserve: int = 0
    #: Bytes that the rows of the page can add to the reply beyond themselves, which `measure` counts exactly.
    rows_reserve: int = 0
    measure: Callable[[Any], int] | None = None


@dataclass(frozen=True, slots=True)
class FragmentRequest:
    """The next fragment of the row that does not fit a page.

    `digest` is the released-row digest that the continuation carried; None on the first fragment.
    """

    start: int = 0
    digest: str | None = None


@dataclass(frozen=True, slots=True)
class PageInfo:
    """What a flat reply reports about the query it answers."""

    fingerprint: str
    mode: str
    offset: int
    omitted_columns: tuple[str, ...] = ()
    fragment: FragmentRequest | None = None
    #: The column that the date bounds read, when the query names none.
    date_column: str | None = None

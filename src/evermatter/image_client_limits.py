"""The image limits of each client class, read from one data file.

They are the providers' limits and move when the providers move them, so they live in
`image_client_limits.json`, which names each row's documentation and the day it was read, and
never in code constants. The class is a hint, not an identity: it comes from the MCP `clientInfo`
name, else the User-Agent, sizes images and grants nothing. A client that matches no row takes
the `default` row.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files

DEFAULT_CLASS = "default"


@dataclass(frozen=True, slots=True)
class ClientImageLimits:
    """One row of the data file; the file's notes say what each value bounds."""

    name: str
    clients: tuple[str, ...]
    tile_side: int
    inline_bytes: int
    inline_side: int
    call_bytes: int
    source_url: str
    source_read: str


@lru_cache(maxsize=1)
def rows() -> tuple[ClientImageLimits, ...]:
    """Every row, in file order, read once."""
    data = json.loads(files("evermatter").joinpath("image_client_limits.json").read_text(encoding="utf-8"))
    return tuple(
        ClientImageLimits(
            name=row["name"],
            clients=tuple(prefix.casefold() for prefix in row["clients"]),
            tile_side=int(row["tile_side"]),
            inline_bytes=int(row["inline_bytes"]),
            inline_side=int(row["inline_side"]),
            call_bytes=int(row["call_bytes"]),
            source_url=row["source"]["url"],
            source_read=row["source"]["read"],
        )
        for row in data["classes"]
    )


def for_client(name: str | None) -> ClientImageLimits:
    """The row whose name prefix the client's name starts with, else `default`."""
    hint = (name or "").strip().casefold()
    by_name = {row.name: row for row in rows()}
    if hint:
        for row in rows():
            if any(hint.startswith(prefix) for prefix in row.clients):
                return row
    return by_name[DEFAULT_CLASS]


def current() -> ClientImageLimits:
    """The row for the client of the MCP call being served; `default` outside one."""
    from .command_surface import mcp_caller_identity

    return for_client(mcp_caller_identity()["client_name"])

"""Draw questions about the installed domain packs of a vault, and ask Python the same ones.

They are not in `drawn.KINDS`: a store has too few packs for many different requests, and no single function of
`evermatter.commands` answers all three questions. So ask every one that `draw` gives, and take Python's reply from `answer`.

The records and the kept archives of packs are files below the vault's managed root (`record.directory()` and the folder of
`record.source_rel`), not rows of the store. So the draw reads those files and leaves the store file closed.
"""

from __future__ import annotations

import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from evermatter import commands, kbdir, layout
from evermatter.domain_packs import held, record, source
from evermatter.domain_packs.errors import PackError
from evermatter.read_engine_packs_state import packs_frame_state

#: The engine's name of the operation. Its part of the frame comes from `frame_state`.
OPERATION = "packs"
#: Where each question's reply says that more follows, and the argument that asks for it.
_NEXT = {"list": ("next_cursor", "cursor"), "held": ("next", "continuation")}


def _require_bound(vault: Path) -> None:
    """Refuse a vault whose managed root is not bound: its packs would be looked for in the wrong folder and seem absent."""
    if layout.managed_of(vault) != kbdir.bound():
        raise RuntimeError("bind the managed root of this vault before its packs are read")


def frame_state(vault: Path) -> dict[str, Any]:
    """The frame's ``state.packs`` for `vault`."""
    _require_bound(Path(vault))
    return packs_frame_state()


def _keys(vault: Path) -> Iterator[str]:
    """The key of each record, over all pages of them."""
    after: str | None = ""
    while after is not None:
        shown, after = record.page_keys(vault, after)
        yield from shown


def _checks(vault: Path, pack: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """One question for each version of `pack` whose archive the vault still keeps."""
    name, installed = pack["id"], pack["version"]
    if (vault / pack["source"]).is_file():
        yield {"what": "check", "pack": name}
        yield {"what": "check", "pack": name, "version": installed}
    for version in pack.get("earlier_sources", {}):
        if version != installed and (vault / record.source_rel(name, version)).is_file():
            yield {"what": "check", "pack": name, "version": version}


def draw(chance: random.Random, vault: Path, _store: Path) -> Iterator[dict[str, Any]]:
    """Each question that the packs of `vault` give, once, in an order of `chance`. Without a pack there is none.

    The next pages of a list come from `follow`.
    """
    _require_bound(vault)
    checks: list[dict[str, Any]] = []
    holds, is_empty = 0, True
    for key in _keys(vault):
        is_empty = False
        try:
            pack, _ = record.read_document(vault, key)
            parts = record.part_documents(pack)
        except (PackError, ValueError):
            continue  # the list and the review still say that this record cannot be read
        holds += sum(isinstance(part, dict) and part.get("held") is not None for part in parts.values())
        checks += _checks(vault, pack)
    if is_empty:
        return
    # A page of each size, up to one that has room to spare.
    sizes = [{"what": "held", "limit": limit} for limit in range(1, holds + 2)]
    requests = [{"what": "list"}, {"what": "held"}, *sizes, *checks]
    chance.shuffle(requests)
    yield from requests


def follow(args: dict[str, Any], reply: Any) -> list[dict[str, Any]]:
    """The request for the page after `reply`, if there is one."""
    ahead, name = _NEXT.get(args["what"], (None, None))
    if name is None or not isinstance(reply, dict) or reply.get(ahead) is None:
        return []
    return [{**args, name: reply[ahead]}]


def answer(vault: Path, args: dict[str, Any]) -> dict[str, Any]:
    """Python's reply to a drawn request, in the shape of the engine's.

    No function of `evermatter.commands` takes these arguments. The list is `op_manage_packs`; the other two are what the
    review of memory and an upgrade call.
    """
    rest = dict(args)
    what = rest.pop("what")
    if what == "list":
        return commands.op_manage_packs(vault, action="list", **rest)
    if what == "held":
        found, status, after = held.review_page(vault, **rest)
        return {"findings": [finding.as_dict() for finding in found], "status": status, "next": after}
    entry = record.read(vault, rest["pack"]).installed()
    pack = source.read_kept_version(vault, entry, rest.get("version") or entry.version)
    parts = [{"id": part.id, "kind": part.kind, "file": part.file, "path": part.path, "registry": part.registry,
              "depends_on": list(part.depends_on)} for part in pack.parts]
    return {"id": pack.id, "version": pack.version, "digest": pack.digest, "parts": parts}

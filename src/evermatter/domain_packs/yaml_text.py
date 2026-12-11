"""YAML text of a pack: read it through the loader the vault uses, refuse a value that is shared, and write none.

A YAML anchor and alias make one container appear in many places. A reader that walks or writes the loaded value then expands it
without bound, so the check reads the loaded value, not the text: it holds for any loader and any spelling of the alias.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import yaml

from .. import vault
from .errors import PackError


def require_tree(value: object, *, where: str, code: str = "PACK_PART_INVALID", **detail: Any) -> None:
    """Refuse a loaded value in which one list or mapping is reached twice; that is how an alias shows after loading."""
    seen: set[int] = set()
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, (dict, list)):
            if id(node) in seen:
                raise PackError(code, f"{where} uses a YAML anchor or alias, which a pack does not allow.",
                                f"Write each value out in {where} instead of reusing it.", **detail)
            seen.add(id(node))
            stack.extend(node.values() if isinstance(node, dict) else node)


def load(text: str, *, where: str, code: str, **detail: Any) -> Any:
    """``vault.yaml_safe_load`` with the shared-value check; a syntax error is the caller's to name."""
    loaded = vault.yaml_safe_load(text)
    require_tree(loaded, where=where, code=code, **detail)
    return loaded


def frontmatter(text: str, *, strict: bool = False, where: str = "a page", **detail: Any) -> tuple[dict[str, Any], str, str | None]:
    """``vault.parse_frontmatter`` with the shared-value check, for every page and part that this package reads."""
    front, body, block = vault.parse_frontmatter(text, strict=strict)
    require_tree(front, where=where, **detail)
    return front, body, block


class _PlainDumper(yaml.SafeDumper):
    """Writes a value that appears twice as two copies; the default writes an anchor that a pack refuses to read back."""

    def ignore_aliases(self, data: object) -> bool:
        return True


def dump(value: Mapping[str, Any]) -> str:
    return yaml.dump(dict(value), Dumper=_PlainDumper, sort_keys=False, allow_unicode=True, default_flow_style=False)

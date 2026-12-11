"""YAML text of a pack: refuse the aliases a reader would expand, and write none."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import yaml

from .errors import PackError


def refuse_aliases(text: str, *, code: str, where: str, fix: str, **detail: Any) -> None:
    """Refuse a YAML anchor or alias in pack text: nested aliases expand without bound when a later step writes the value out."""
    try:
        refused = any(isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None
                      for event in yaml.parse(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError:
        return  # The loader that follows names the syntax error.
    if refused:
        raise PackError(code, f"{where} uses a YAML anchor or alias, which a pack does not allow.", fix, **detail)


class _PlainDumper(yaml.SafeDumper):
    """Writes a value that appears twice as two copies; the default writes an anchor that a pack refuses to read back."""

    def ignore_aliases(self, data: object) -> bool:
        return True


def dump(value: Mapping[str, Any]) -> str:
    return yaml.dump(dict(value), Dumper=_PlainDumper, sort_keys=False, allow_unicode=True, default_flow_style=False)

"""The EVERMATTER_ and KB_MCP_ names of the EXOMEM_ settings that cellctl reads or screens,
and the prefix cellctl writes for a cell, chosen from the cell's image release.

cellctl cannot import the substrate's `exomem.env_compat`, so it holds the rule here. The module
imports only the standard library: `tests/test_setting_names_in_step.py` loads it by path, without
cellctl's dependencies, and fails when its answers differ from `env_compat`'s.
"""

from __future__ import annotations

import logging
import os

# The product's closed naming history, in precedence order after EXOMEM_.
ALIAS_PREFIXES = ("EVERMATTER_", "KB_MCP_")
CANONICAL_PREFIX = "EXOMEM_"
# The prefix cellctl writes into a cell whose image reads it.
EMITTED_PREFIX = "EVERMATTER_"
# rename-agent-surfaces-to-evermatter S1: the first release whose cell image reads EVERMATTER_ names.
EVERMATTER_READERS_RELEASE = (0, 206, 0)


def canonical_name(name: str) -> str:
    """The EXOMEM_ name that `name` sets: an alias name maps to it, any other name to itself."""
    for prefix in ALIAS_PREFIXES:
        if name.startswith(prefix):
            return CANONICAL_PREFIX + name[len(prefix) :]
    return name


def setting(name: str) -> str | None:
    """The value of `name`; an EXOMEM_ name also reads its alias names when it is unset.

    `name` wins over its aliases. A differing EVERMATTER_ value logs one warning that names both
    variables, never the values.
    """
    value = os.environ.get(name)
    if not name.startswith(CANONICAL_PREFIX):
        return value
    for prefix in ALIAS_PREFIXES:
        alias = prefix + name[len(CANONICAL_PREFIX) :]
        alias_value = os.environ.get(alias)
        if alias_value is None:
            continue
        if value is None:
            value = alias_value
        elif prefix == "EVERMATTER_" and alias_value != value:
            logging.getLogger(__name__).warning("%s and %s differ; using %s", alias, name, name)
    return value


def emitted_prefix(release: tuple[int, int, int] | None) -> str:
    """The prefix of the setting names cellctl writes for a cell image of `release`."""
    # An image with no known release may predate S1; every release reads EXOMEM_, so the old names are safe.
    if release is None or release < EVERMATTER_READERS_RELEASE:
        return CANONICAL_PREFIX
    return EMITTED_PREFIX


def emitted_name(name: str, prefix: str) -> str:
    """`name`, an EXOMEM_ setting name or one of its aliases, under `prefix`; any other name as written."""
    canonical = canonical_name(name)
    if not canonical.startswith(CANONICAL_PREFIX):
        return name
    return prefix + canonical[len(CANONICAL_PREFIX) :]

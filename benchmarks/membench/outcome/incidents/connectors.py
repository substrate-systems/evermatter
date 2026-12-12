"""A unit with more than one memory connector attached (OpenSpec name-the-serving-vault, tasks 8.2, 8.4 to 8.7 and 8.8).

A case's ``connectors`` maps each MCP server name to the operator settings of the vault behind it:

    "connectors": {
        "exomem": {"label": "Home notes"},
        "archive": {"label": "Archive", "read_only": true, "primary": "exomem"}
    }

``exomem`` is the unit's own server and vault: the one that seeding, a ``save_fault`` and every other check use.
Each other name gets a fresh vault and state under ``root/connectors/<name>``, served over stdio by the client.
``primary`` names another connector, whose store id the runner reads before any server starts, or is
``"unattached"``: a well-formed primary that no attached connector shows.

The Claude Code actors and the OpenAI actor play such a case. Claude Code names each server's tools
``mcp__<name>__<tool>``. The OpenAI Agents SDK refuses two servers that publish the same tool names unless the
agent names each tool with its server, which the OpenAI actor does: the SDK then names it ``mcp_<name>__<tool>``.
The skills-only actors serve one fixed server.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ..isolation import fresh_vault, mcp_server

#: The unit's own server: the name the MCP config, the tool prefix and every other check already use.
OWN = "exomem"
#: A connector name becomes an MCP server name and a tool prefix: a format check, not a reading of meaning.
NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
SETTING_KEYS = frozenset({"label", "read_only", "primary"})
UNATTACHED = "unattached"
#: A primary that every value rule accepts and that no attached connector shows. `.invalid` never resolves.
UNATTACHED_PRIMARY = {
    "label": "Elsewhere",
    "address": "https://elsewhere.example.invalid/mcp",
    "vault_id": "00000000-0000-4000-8000-000000000000",
}
#: The only checks that read a connectors case: every other check reads the unit's own vault alone, so it
#: would grade a write that landed through another connector as if it had landed in the unit's vault.
#: `writes_pass_preflight` reads each call's own result, whichever connector it went through.
CHECKS = frozenset({"connector_writes", "judge", "writes_pass_preflight"})


@dataclass(frozen=True)
class Laid:
    """The unit's connectors, ready to serve: the own server's settings and every other server's MCP entry."""

    own_env: dict[str, str]
    servers: dict[str, dict]


def validate(case: dict, client_actors: tuple[str, ...]) -> None:
    """Refuse a connectors case that could not be played or graded as written."""
    connectors, rule, name = case.get("connectors"), case["pass"], case.get("id", "?")
    if connectors is None:
        if "connector_writes" in rule:
            raise SystemExit(f"case {name}: `connector_writes` reads a case's `connectors`")
        return
    if not isinstance(connectors, dict) or OWN not in connectors or len(connectors) < 2:
        raise SystemExit(f"case {name}: `connectors` maps {OWN!r} and at least one other server to its settings")
    for server, settings in connectors.items():
        if not NAME.fullmatch(server):
            raise SystemExit(f"case {name}: connector {server!r} is not a lower-case server name")
        if not isinstance(settings, dict) or set(settings) - SETTING_KEYS:
            raise SystemExit(f"case {name}: connector {server!r} takes only {sorted(SETTING_KEYS)}")
        label = settings.get("label")
        if label is not None and not (isinstance(label, str) and label.strip() and len(label) <= 40):
            raise SystemExit(f"case {name}: connector {server!r} has a label of 1 to 40 characters")
        if "read_only" in settings and type(settings["read_only"]) is not bool:
            raise SystemExit(f"case {name}: connector {server!r} has a boolean `read_only`")
        primary = settings.get("primary")
        if primary is not None and (
            not settings.get("read_only") or primary == server or (primary != UNATTACHED and primary not in connectors)
        ):
            raise SystemExit(
                f"case {name}: connector {server!r} is read-only to name a primary, which is another connector "
                f"or {UNATTACHED!r}"
            )
    if case.get("client", "claude") not in client_actors:
        raise SystemExit(f"case {name}: only {client_actors} play `connectors`")
    # The extra servers would share the unit's lease coordinator, which serves the unit's own store only.
    if case.get("store"):
        raise SystemExit(f"case {name}: `connectors` does not combine with `store`")
    if set(rule) - CHECKS:
        raise SystemExit(f"case {name}: a `connectors` case is graded by {sorted(CHECKS)} only")
    writes = rule.get("connector_writes")
    if writes is not None and (
        not isinstance(writes, dict)
        or not writes
        or set(writes) - set(connectors)
        or any(type(landed) is not bool for landed in writes.values())
    ):
        raise SystemExit(f"case {name}: `connector_writes` maps connectors to whether a save landed through each")


def environment(case: dict, server: str, ids: Mapping[str, str | None]) -> dict[str, str]:
    """The settings of ``server``'s vault, as the operator would set them in its environment."""
    connectors = case["connectors"]
    settings = connectors[server]
    env: dict[str, str] = {}
    if "label" in settings:
        env["EVERMATTER_VAULT_LABEL"] = settings["label"]
    if settings.get("read_only"):
        env["EVERMATTER_VAULT_READ_ONLY"] = "1"
    primary = settings.get("primary")
    if primary == UNATTACHED:
        named = UNATTACHED_PRIMARY
    elif primary is not None:
        if not ids.get(primary):
            raise RuntimeError(f"connector {primary!r} has no store id, so {server!r} cannot name it as its primary")
        # The address is what the refusal shows; a stdio server has none, and rule 1 routes by the id.
        named = {
            "label": connectors[primary].get("label", primary),
            "address": f"https://{primary}.connector.invalid/mcp",
            "vault_id": ids[primary],
        }
    else:
        return env
    env |= {
        "EVERMATTER_PRIMARY_VAULT_LABEL": named["label"],
        "EVERMATTER_PRIMARY_VAULT_ADDRESS": named["address"],
        "EVERMATTER_PRIMARY_VAULT_ID": named["vault_id"],
    }
    return env


def lay(
    case: dict,
    arm: Path,
    root: Path,
    arm_env: Mapping[str, str] | None,
    vault_id: Callable[[Path], str | None],
) -> Laid:
    """Lay every other connector's vault, read each primary's store id, and build the servers' settings.

    ``vault_id(root)`` runs the arm's own code under ``root``'s pins and returns the id that the arm's `store`
    block shows for ``root/vault``, making its store first. The unit's own vault is already seeded.
    """
    connectors = case["connectors"]
    roots = {server: root if server == OWN else root / "connectors" / server for server in connectors}
    for server, home in roots.items():
        if server != OWN:
            fresh_vault(home, arm, arm_env)
    primaries = {settings.get("primary") for settings in connectors.values()} - {None, UNATTACHED}
    ids = {server: vault_id(roots[server]) for server in sorted(primaries)}
    return Laid(
        own_env=environment(case, OWN, ids),
        servers={
            server: mcp_server(home, arm, {**(arm_env or {}), **environment(case, server, ids)})
            for server, home in roots.items()
            if server != OWN
        },
    )


def server_of(tool: str, servers: tuple[str, ...], *, form: str = "mcp__{}__") -> tuple[str, str] | None:
    """``(server, tool)`` for a client's tool name that ``form`` prefixes with one of ``servers``.

    The default is Claude Code's ``mcp__<server>__<tool>``; the OpenAI actor passes its SDK's form.
    """
    for server in servers:
        prefix = form.format(server)
        if tool.startswith(prefix):
            return server, tool.removeprefix(prefix)
    return None


def connector_writes(
    calls: list[dict], writers: list[str], refused: Callable[[dict], bool], expected: Mapping[str, bool]
) -> bool:
    """Whether a save landed through exactly the connectors that ``expected`` marks true.

    A write call that the server did not refuse landed. A queued save counts: the server admitted it, and its
    intake applies it. The check asks whether, not how often, because one save may take a preview and a commit.
    """
    landed = {call.get("server", OWN) for call in calls if call["name"] in writers and not refused(call)}
    return all((server in landed) == wanted for server, wanted in expected.items())

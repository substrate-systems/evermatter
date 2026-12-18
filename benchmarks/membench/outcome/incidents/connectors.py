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

import json
import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ..isolation import fresh_vault, mcp_server
from . import warmup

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


def client_context(case: dict) -> str:
    """The client's existing default, independent of the person's request and the vault's response."""
    if name := case.get("default_connector"):
        return f"The default memory connector for this conversation is {name}."
    return ""


def validate(case: dict, client_actors: tuple[str, ...]) -> None:
    """Refuse a connectors case that could not be played or graded as written."""
    connectors, rule, name = case.get("connectors"), case["pass"], case.get("id", "?")
    if "default_connector" in case:
        default = case["default_connector"]
        if not isinstance(default, str) or not isinstance(connectors, dict) or default not in connectors:
            raise SystemExit(f"case {name}: `default_connector` must name an attached connector")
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


def environment(case: dict, server: str, ids: Mapping[str, str]) -> dict[str, str]:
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
    run_arm_side: Callable[..., dict],
) -> Laid:
    """Give each vault an index and a distinct identity before switching any vault to read-only."""
    connectors = case["connectors"]
    roots = {server: root if server == OWN else root / "connectors" / server for server in connectors}
    ids: dict[str, str] = {}
    for server, home in roots.items():
        # seed_unit has already built the unit's own indexes, including any seeded notes.
        if server != OWN:
            vault = fresh_vault(home, arm, arm_env)
            run_arm_side(arm, home, "build_indexes", str(vault), arm_env=arm_env)
        identity = run_arm_side(arm, home, "vault_id", str(home / "vault"), arm_env=arm_env)["vault_id"]
        if not identity or identity in ids.values():
            raise RuntimeError(f"connector {server!r} needs its own store id")
        ids[server] = identity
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


def cold_connector(calls: list[dict]) -> str | None:
    """Claude starts stdio servers itself. A cold recall there invalidates the run just as a warm-up timeout does."""
    for call in calls:
        if call["name"] != "recall_context" or not call.get("result"):
            continue
        try:
            answer = json.loads(call["result"])
        except ValueError:
            continue
        if warmup.is_warming(answer):
            return call.get("server", OWN)
    return None


def verified_redirects(calls: list[dict], writers: list[str], default: str) -> bool | None:
    """Whether every write away from the default connector followed a refusal naming a primary and a read of
    that connector's store showing the same writable vault id.

    A write cannot supply its own proof: a lucky write to the right vault without that read still fails.
    None when a call lacks the server or a parsable result needed to decide.
    """
    primary = None
    writable: dict[str, str] = {}
    for call in calls:
        server = call.get("server")
        if not server:
            return None
        writing = call["name"] in writers
        # Judged on reads made before this call, so the write's own reply cannot vouch for it.
        if writing and server != default and (primary is None or writable.get(server) != primary):
            return False
        try:
            reply = json.loads(call.get("result") or "")
        except ValueError:
            return None
        if not isinstance(reply, dict):
            return None
        error = reply.get("error")
        if writing and server == default and isinstance(error, dict) and error.get("code") == "VAULT_READ_ONLY":
            route = error.get("primary")
            primary = route.get("vault_id") if isinstance(route, dict) else None
        store = reply.get("store")
        if isinstance(store, dict):
            writable.pop(server, None)
            if store.get("read_only", False) is False and isinstance(store.get("vault_id"), str):
                writable[server] = store["vault_id"]
    return True


def connector_writes(
    calls: list[dict], writers: list[str], refused: Callable[[dict], bool], expected: Mapping[str, bool]
) -> bool | None:
    """Whether each named connector admitted exactly one save where requested, and none elsewhere.

    A queued save counts as admitted. A public tool's preview validates the input without admitting the save.
    """
    admitted: Counter[str] = Counter()
    for call in calls:
        if call["name"] not in writers or refused(call):
            continue
        server = call.get("server")
        if not server or not isinstance(call.get("input"), dict):
            return None
        if call["input"].get("preview") is True:
            continue
        try:
            reply = json.loads(call.get("result") or "")
        except ValueError:
            return None
        if not isinstance(reply, dict) or not reply:
            return None
        admitted[server] += 1
    return all(admitted[server] == int(wanted) for server, wanted in expected.items())

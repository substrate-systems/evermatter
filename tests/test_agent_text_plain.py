"""Every identifier-shaped token in agent-facing text resolves to a real thing.

A description or instruction may name a field, an enum value, a rare knob, a tool, a door
operation or a reply-contract key — and nothing else. Plain words carry no such token, so
this gate needs no word list: it extracts the identifier-shaped tokens (backticked spans
without whitespace, `snake_case`, `dotted.names`, `UPPER_CASE` codes) and resolves each
against the published surface.

Covered text: every tool's description and field descriptions (typed wire models, the
passthrough commands' docstrings, the door schemas), `SERVER_INSTRUCTIONS` and the hook
nudge texts in `_hooks/evermatter_retrieve_nudge.py`. Server instructions and hook texts
resolve against every tool; a tool's own text resolves against its own schema, its leaf
parameters (`options`/`fields` rare knobs), all tool names, the reply keys
`REPLY_CONTRACT_KEYS` below holds, and — for `read_instructions` and the two
doors — the door operation names.
"""

from __future__ import annotations

import inspect
import re
import typing
from collections.abc import Mapping
from typing import Any

from test_agent_upload_handoff import upload_env  # noqa: F401 - `upload_env` is the fixture
from test_cloud_download_ticket import clock  # noqa: F401 - `clock` is the fixture
from test_cloud_original_download import _cloud_tool_result, _headers_with_key, _preserved_original
from test_cloud_upload_bridge import cell  # noqa: F401 - `cell` is the fixture

from evermatter import commands as commands_module
from evermatter import planning, public_surface, public_tools, read_next_action
from evermatter import server as server_module
from evermatter._hooks import evermatter_retrieve_nudge as nudge
from evermatter.governance import principal

#: The reply keys every tool reply may carry, so a description can name them. `limits` is the recall
#: reply's not-checked list; `more` and `continuation` page a read; `retry` and `candidates` belong
#: to a refusal's reply. Listed once so the identifier gate resolves them without a word list.
REPLY_CONTRACT_KEYS = (
    "user_summary",
    "next_action",
    "notice",
    "limits",
    "retry",
    "candidates",
    "more",
    "continuation",
    # Every reply carries the serving vault's `store` block (serving-vault-identity); rule 3 names its id.
    "store.vault_id",
    "vault_id",
)

_BACKTICK = re.compile(r"`([^`\s]+)`")
_SNAKE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
_CAMEL = re.compile(r"\b[a-z][a-z0-9]*(?:[A-Z][a-zA-Z0-9]*)+\b")
_DOTTED = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\b")
_UPPER = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")


def _tokens(text: str) -> set[str]:
    found = set(_BACKTICK.findall(text))
    bare = _BACKTICK.sub(" ", text)
    # A qualified operation is one identifier. Its suffix need not be a standalone tool or field.
    found.update(_DOTTED.findall(bare))
    bare = _DOTTED.sub(" ", bare)
    found.update(_SNAKE.findall(bare))
    found.update(_CAMEL.findall(bare))
    found.update(_UPPER.findall(bare))
    return {token.rstrip(".,;:") for token in found}


def _schema_terms(node: Any, prop: str | None = None) -> set[str]:
    """Field names and enum values at any depth; a nested key also resolves as `parent.child`."""
    terms: set[str] = set()
    if isinstance(node, Mapping):
        props = node.get("properties")
        if isinstance(props, Mapping):
            for name, sub in props.items():
                terms.add(name)
                if prop:
                    terms.add(f"{prop}.{name}")
                terms.update(_schema_terms(sub, name))
        for key, value in node.items():
            if key in {"enum", "const"}:
                terms.update(v for v in (value if isinstance(value, list) else [value]) if isinstance(v, str))
            elif key != "properties":
                terms.update(_schema_terms(value, prop))
    elif isinstance(node, list):
        for item in node:
            terms.update(_schema_terms(item, prop))
    return terms


def _enum_terms(annotation: Any) -> set[str]:
    if typing.get_origin(annotation) is typing.Literal:
        return {a for a in typing.get_args(annotation) if isinstance(a, str)}
    terms: set[str] = set()
    for arg in typing.get_args(annotation):
        if arg is type(None):
            continue
        terms.update(_enum_terms(arg))
    return terms


def _leaf_terms(leaf) -> set[str]:
    terms: set[str] = set()
    try:
        hints = typing.get_type_hints(leaf)
    except Exception:  # noqa: BLE001 - an unresolvable hint contributes no terms
        hints = {}
    for annotation in hints.values():
        terms.update(_enum_terms(annotation))
    return terms


def _tool_allowed(name: str, wire: public_tools.WireTool, commands) -> set[str]:
    allowed = set(_schema_terms(public_surface._tool_schema(wire)))
    for route in wire.routes:
        allowed.update(public_surface._params(route.command))
        if route.bag:
            # A rare argument of the command travels in the tool's bag, so it is named through it.
            allowed.update(f"{route.bag}.{argument}" for argument in public_surface._params(route.command))
    allowed.update(public_tools.TOOLS)
    allowed.update(public_surface.DOORS.values())
    allowed.update(public_surface.PASSTHROUGH_COMMANDS.values())
    allowed.update(REPLY_CONTRACT_KEYS)
    if any(route.command == "plan_memory" for route in wire.routes):
        # A plan write that sets a window field or the last day adds it to the plan's item schema, so they resolve on
        # every plan tool.
        allowed.update({*planning.WINDOW_FIELDS, planning.LAST_DAY})
    # Door operations resolve on every surface: any agent may call them through a door.
    for ops in commands["surface"].doors.values():
        allowed.update(ops)
    return allowed


def _command_texts(command) -> dict[str, str]:
    """A passthrough command's agent text: its description plus each Args line."""
    doc = inspect.getdoc(command.leaf) or ""
    texts = {"<description>": re.split(r"(?m)^Args:", doc, maxsplit=1)[0]}
    in_args = False
    for line in doc.splitlines():
        stripped = line.strip()
        if stripped.startswith("Args:"):
            in_args = True
            continue
        if in_args:
            if stripped and not line.startswith("    "):
                break
            match = re.match(r"([a-z_][a-z0-9_]*): (.+)", stripped)
            if match:
                texts[match.group(1)] = match.group(2)
    return texts


def _schema_descriptions(node: Any, path: str = "") -> dict[str, str]:
    """Every `description` a schema carries, keyed by its dotted property path,
    so nested shapes (conversation.focus, items of a list field) are gated too."""
    texts: dict[str, str] = {}
    if isinstance(node, Mapping):
        if path and isinstance(node.get("description"), str):
            texts[path] = node["description"]
        props = node.get("properties")
        if isinstance(props, Mapping):
            for name, sub in props.items():
                texts.update(_schema_descriptions(sub, f"{path}.{name}" if path else name))
        for key, value in node.items():
            if key != "properties":
                texts.update(_schema_descriptions(value, path))
    elif isinstance(node, list):
        for item in node:
            texts.update(_schema_descriptions(item, path))
    return texts


def _wire_texts(wire: public_tools.WireTool) -> dict[str, str]:
    texts = {"<description>": wire.description}
    for field_name, info in wire.model.model_fields.items():
        if info.description:
            texts[field_name] = info.description
    texts.update(_schema_descriptions(public_surface._tool_schema(wire)))
    return texts


def _hook_texts() -> dict[str, str]:
    texts = {
        name: value
        for name, value in vars(nudge).items()
        if isinstance(value, str) and " " in value and name.isupper()
    }
    texts["_COMPAT_NEXT_ACTION"] = " ".join(nudge._COMPAT_NEXT_ACTION.values())
    return texts


def _all_tool_allowed(commands) -> set[str]:
    allowed: set[str] = set()
    for name, wire in public_tools.TOOLS.items():
        allowed.update(_tool_allowed(name, wire, commands))
    for command in commands["registry"].values():
        allowed.update(public_surface._params(command.name))
        allowed.update(_leaf_terms(command.leaf))
    if "activate_context" in commands["registry"]:
        from evermatter import working_set_conversation

        allowed.update(_schema_terms({"properties": {"conversation": working_set_conversation.public_input_schema()}}))
    for ops in commands["surface"].doors.values():
        allowed.update(ops)
    return allowed


def _check(texts: Mapping[str, str], allowed: set[str], where: str) -> list[str]:
    bad = []
    for label, text in texts.items():
        for token in sorted(_tokens(text)):
            if token not in allowed:
                bad.append(f"{where} {label}: {token}")
    return bad


def _key_paths(value: Any, prefix: str = "") -> set[str]:
    paths: set[str] = set()
    if isinstance(value, Mapping):
        for key, child in value.items():
            paths.add(prefix + key)
            paths |= _key_paths(child, f"{prefix}{key}.")
    return paths


def _upload_reply_fields(upload_env) -> set[str]:  # noqa: F811
    """The key paths of one reply the server serves for `upload`, so a description naming one resolves."""
    vault, who, *_ = upload_env
    with principal.request_scope(who):
        reply = commands_module.op_preserve_artifacts(vault, scope="Test", category="Audio",
                                                      upload={"path": "/data/board pack.pdf"})
    return _key_paths(reply)


def test_every_agent_text_identifier_resolves(upload_env):  # noqa: F811
    surface = public_surface.public_surface()
    registry = {c.name: c for c in commands_module.PRODUCT_COMMANDS}
    ctx = {"surface": surface, "registry": registry}

    bad: list[str] = []
    upload_reply = _upload_reply_fields(upload_env)
    for name, wire in public_tools.TOOLS.items():
        allowed = _tool_allowed(name, wire, ctx)
        if name in ("save_source", "save_evidence", "upload_files"):
            allowed |= upload_reply
        if name == "download_files":
            continue  # Its reply comes from a Cloud cell: the next test serves one.
        bad += _check(_wire_texts(wire), allowed, name)
    for command, public in public_surface.PASSTHROUGH_COMMANDS.items():
        cmd = registry[command]
        allowed = set(public_surface._params(command))
        allowed.update(_leaf_terms(cmd.leaf))
        if command == "activate_context":
            from evermatter import working_set_conversation

            allowed.update(_schema_terms({"properties": {"conversation": working_set_conversation.public_input_schema()}}))
        allowed.update(public_tools.TOOLS)
        allowed.update(public_surface.DOORS.values())
        allowed.update(public_surface.PASSTHROUGH_COMMANDS.values())
        allowed.update(REPLY_CONTRACT_KEYS)
        for ops in surface.doors.values():
            allowed.update(ops)
        bad += _check(_command_texts(cmd), allowed, public)
    for effect, door in public_surface.DOORS.items():
        title, description = public_surface._DOOR_TEXT[effect]
        schema = public_surface.door_schema(
            door, surface.door_operations(door, registry.values(), listed=True)
        )
        allowed = set(_schema_terms(schema)) | set(surface.doors[door])
        allowed.update(public_tools.TOOLS)
        allowed.update(public_surface.DOORS.values())
        allowed.update(public_surface.PASSTHROUGH_COMMANDS.values())
        allowed.update(REPLY_CONTRACT_KEYS)
        texts = {"<description>": description}
        texts.update(_schema_descriptions(schema))
        bad += _check(texts, allowed, door)

    everywhere = _all_tool_allowed(ctx)
    bad += _check({"SERVER_INSTRUCTIONS": server_module.SERVER_INSTRUCTIONS}, everywhere, "server")
    # The level-neutral hook text names the block of `read_instructions` that holds the level, and the levels in it.
    served = commands_module.op_bootstrap(upload_env[0])
    levels = {"engagement", *served["engagement"]["levels"]}
    bad += _check(_hook_texts(), everywhere | levels, "hook")
    assert not bad, "unresolved identifier tokens:\n" + "\n".join(bad)


def test_download_text_names_only_what_a_cloud_reply_holds(cell, clock):  # noqa: F811
    key, app, vault = cell
    _, path = _preserved_original(vault)
    reply = _cloud_tool_result(app, _headers_with_key(key), path)
    ctx = {"surface": public_surface.public_surface(), "registry": {c.name: c for c in commands_module.PRODUCT_COMMANDS}}
    wire = public_tools.TOOLS["download_files"]
    allowed = _tool_allowed("download_files", wire, ctx)

    (handed,) = reply["artifacts"]
    bad = _check(_wire_texts(wire), allowed | _key_paths(handed), "download_files")
    assert not bad, "unresolved identifier tokens:\n" + "\n".join(bad)


def test_hook_compat_templates_resolve():
    from evermatter import commands as commands_module

    # The registry is what lets a template name an argument or value of a command, such as `trigger`.
    registry = {c.name: c for c in commands_module.PRODUCT_COMMANDS}
    bad = _check(
        {"templates": " ".join(read_next_action.templates("`recall_context`", "`read_page`", "`search_memory`").values())},
        _all_tool_allowed({"surface": public_surface.public_surface(), "registry": registry}),
        "next_action",
    )
    assert not bad, "unresolved identifier tokens:\n" + "\n".join(bad)


def test_reply_contract_keys_cover_reply_shape_terms():
    keys = set(REPLY_CONTRACT_KEYS)
    for needed in ("user_summary", "next_action", "notice", "limits", "retry", "candidates", "more", "continuation"):
        assert needed in keys

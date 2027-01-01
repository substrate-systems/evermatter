"""The agent-facing tool surface: typed tools, two doors, and the calls that reach them.

An agent sees 20 typed tools (`public_tools`), `recall_context`, and two doors:
`inspect_memory` (reads) and `manage_memory` (writes). A door takes
`{"operation": "<area>.<action>", "arguments": {...}}`, and `operation` is a closed enum.

Nothing here declares an operation a second time. A typed tool names the grouped commands it
stands for. Every other operation of a converted command is a door operation, named from its
grouped command and kind (`operation_entries`). Each door operation routes through its nested
rendering, which stays an internal routing record: it is neither listed nor callable, and
`command_surface.resolve_invocation` still checks it against the command's own argument rules.
Authorization, the writer lease, egress and the ledger see the grouped command as they always did.
"""

from __future__ import annotations

import functools
import inspect
import json
import typing
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from difflib import get_close_matches
from pathlib import Path
from typing import Any

from . import capabilities, file_routes, operation_entries, query_names, wire_refusal
from .capabilities import FULL_LIST, OPENAI_LIST
from .operation_entries import Effect, Rendering
from .public_tools import TOOLS, Context, Refusal, WireTool
from .write_intake_settle import SETTLE_CALL, dismissal_help

#: The tools that keep their grouped command's own spelling and arguments: the recall contract
#: and the two Cloud transfer tools. They are listed as the command registry publishes them.
PASSTHROUGH_COMMANDS: dict[str, str] = {  # nosemgrep: ep-word-dict -- closed public names of the commands that keep their own spelling.
    "activate_context": "recall_context",
    "observe_transfer": "observe_transfer",
    "transfer_memory": "transfer_memory",
}

DOORS: dict[Effect, str] = {"read": "inspect_memory", "write": "manage_memory"}  # nosemgrep: ep-word-dict -- the two door names, one per effect.

#: Operations a door never carries because a typed tool or another operation replaces them.
#: `audit` is a maintenance finding list; `compilation` is `compile_source`'s draft. The five
#: settings operations leave the doors for `memory_settings`, and `_SETTINGS_MOVED` gives each
#: call's retry.
_DROPPED: frozenset[tuple[str, str]] = frozenset({  # nosemgrep: ep-word-set -- closed review modes the surface retires.
    ("review_memory", "audit"), ("review_memory", "compilation"),
    ("configure_memory", "settings"), ("configure_memory", "set"), ("configure_memory", "clear"),
    ("triage_memory", "set-family"), ("triage_memory", "set-envelope"),
})

#: The door reads that take their one required field under another name (`read_by_its_one_field`). None of them writes,
#: or previews or queues a write, and each refuses a value that names nothing, so the caller then gets the refusal that
#: names the field. An operation joins only when both are true of it.
_ONE_FIELD_READS: frozenset[tuple[str, str]] = frozenset({  # nosemgrep: ep-word-set -- closed operations of the surface.
    ("read_media", "video"), ("read_media", "preview"), ("read_media", "audio"),
    ("review_memory", "item"), ("review_memory", "write-advisory-result"),
    ("adoption_studio", "work-item"),
})

#: Door operation name -> (command, rendering, kind), for every settings operation that moved to
#: `memory_settings`. A call to one is refused with a retry naming `memory_settings` and its
#: matching arguments, spelled by the moved operation's own rendering.
_SETTINGS_MOVED: dict[str, tuple[str, str, str]] = {  # nosemgrep: ep-word-dict -- the closed set of moved door operations.
    "settings.inspect": ("configure_memory", "bootstrap", "settings"),
    "settings.set": ("configure_memory", "change_settings", "set"),
    "settings.clear": ("configure_memory", "change_settings", "clear"),
    "review.set_family": ("triage_memory", "triage_memory", "set-family"),
    "review.set_envelope": ("triage_memory", "triage_memory", "set-envelope"),
}

#: The area that prefixes each converted command's door operations. A closed API name set.
_AREAS: dict[str, str] = {  # nosemgrep: ep-word-dict -- the closed area names of the door operations.
    "configure_memory": "settings", "coordination_status": "writer", "viewer_map": "graph",
    "query_dataset": "dataset", "browse_memory": "files", "manage_memory_file": "files",
    "episode_memory": "episodes", "compile_source": "sources", "process_media": "media",
    "read_media": "media", "review_memory": "review", "review_item_context": "review",
    "connect_memory": "connections", "adopt_vault": "imports", "adoption_studio": "imports",
    "maintain_memory": "maintenance", "triage_memory": "review", "schema_memory": "schema", "govern_memory": "governance",
    "record_memory": "records", "plan_memory": "plans", "approve_procedure": "procedures", "manage_faces": "faces",
    "manage_voice_prints": "voice_prints", "manage_packs": "pack",
    "observe_memory": "observations", "bootstrap": "instructions",
    "inspect_captured_sources": "sources",
    "transfer_artifact": "uploads",
    "inspect_name_drift": "maintenance", "inspect_saved_days": "saves",
    "inspect_source_url": "sources",
    "search_public_transcripts": "videos", "read_public_page": "web",
    "inspect_capture_erasure_policy": "sources",
    "reserve_source_capture": "sources", "settle_source_capture": "sources", "erase_captured_source": "sources",
    "read_guarded_note": "notes", "create_guarded_note": "notes", "supersede_guarded_note": "notes",
    "set_guarded_note_status": "notes",
}
def command_area(command: str) -> str | None:
    """The area that prefixes `command`'s door operations, or None for a command with no door operations."""
    return _AREAS.get(command)


#: Renderings that sit in another area than their command's.
_RENDERING_AREAS: dict[str, str] = {  # nosemgrep: ep-word-dict -- the closed rendering names whose area differs.
    "grant_session_access": "access", "change_session_access": "access",
    "manage_authorization_session": "session",
}
#: A door operation's action, where the kind alone would read badly or collide with a read twin.
_KIND_NAMES: dict[tuple[str, str], str] = {  # nosemgrep: ep-word-dict -- the closed grouped kinds whose door action differs.
    ("configure_memory", "settings"): "inspect", ("coordination_status", "writer-status"): "status",
    ("viewer_map", "graph"): "map", ("query_dataset", "dataset"): "query",
    ("browse_memory", "folder-list"): "folders",
    ("manage_memory_file", "files"): "list", ("manage_memory_file", "trash-list"): "trash",
    ("manage_memory_file", "propose-reclassification"): "reclassify",
    ("manage_memory_file", "validate-create"): "create", ("manage_memory_file", "validate-append"): "append",
    ("manage_memory_file", "validate-move"): "move", ("manage_memory_file", "validate-classify"): "classify",
    ("observe_memory", "validate-move"): "move", ("observe_memory", "validate-embed"): "embed",
    ("adopt_vault", "scan-only"): "scan",
    ("maintain_memory", "collections-store"): "collections", ("maintain_memory", "collections-cutover"): "cutover",
    ("maintain_memory", "maintenance-job"): "job", ("maintain_memory", "maintenance-job-cancel"): "cancel_job",
    ("maintain_memory", "collections-store-adopt-local"): "adopt_local",
    ("maintain_memory", "collections-store-export"): "export",
    ("review_memory", "question"): "question", ("review_item_context", "item-context"): "item_context",
    ("review_memory", "write-advisory-result"): "advisory_result",
}


def _triage_kind(arguments: Mapping[str, Any]) -> str:
    """The kind of a `triage_memory` call. The leaf tells them apart by the namespace of `ref`, which it owns."""
    from . import envelope, review_state

    ref = str(arguments.get("ref") or "")
    if arguments.get("action") == "decide-vocabulary":
        return "decide-vocabulary"
    if arguments.get("action") == "redeem-save":
        return "redeem-save"
    if envelope.is_envelope_ref(ref):
        return "set-envelope"
    return "set-family" if review_state.is_family_ref(ref) else "decision"


#: Grouped commands whose renderings have no selector but several kinds: the kind a call stands for.
_KIND_OF_CALL: dict[str, Any] = {"triage_memory": _triage_kind}  # nosemgrep: ep-word-dict -- the one grouped command whose kinds its own ref namespaces select.


@dataclass(frozen=True, slots=True)
class DoorOp:
    name: str
    door: str
    command: str
    rendering: str
    kind: str
    effect: Effect


def _action_name(command: str, rendering: str, kind: str) -> str:
    named = _KIND_NAMES.get((command, kind))
    return named if named is not None else kind.replace("-", "_")


def _door_ops(
    renderings: Iterable[tuple[str, Rendering]], tools: Mapping[str, WireTool],
) -> dict[str, dict[str, DoorOp]]:
    """Every operation that no typed tool claims, by door and name."""
    doors: dict[str, dict[str, DoorOp]] = {name: {} for name in DOORS.values()}
    claimed = {claim[:2] for tool in tools.values() for claim in tool.claims}
    for command, rendering in renderings:
        for kind in rendering.kinds:
            if (command, kind) in claimed or (command, kind) in _DROPPED:
                continue
            area = _RENDERING_AREAS.get(rendering.name) or _AREAS[command]
            # Curation kinds read as one workflow of their own, not as maintenance findings.
            if command == "maintain_memory" and kind.startswith("curation-"):
                area, action = "curation", kind.removeprefix("curation-").replace("-", "_")
            else:
                action = _action_name(command, rendering.name, kind)
            name = f"{area}.{action}"
            door = DOORS[rendering.effect]
            if name in doors[door]:
                raise RuntimeError(f"two operations share the door name {door}:{name}")
            doors[door][name] = DoorOp(name, door, command, rendering.name, kind, rendering.effect)
    return doors


@functools.cache
def _params(command: str) -> frozenset[str]:
    from . import commands as commands_module

    return next((frozenset(p.name for p in c.params) for c in commands_module.PRODUCT_COMMANDS if c.name == command), frozenset())


_CONTEXT = Context(_params)

#: What an app that calls a tool its list does not have should do next.
REFRESH_THE_LIST = "This app holds an old list of tools: refresh the Evermatter connection in it, or start a new chat."


@dataclass(frozen=True)
class ListHelp:
    """What `read_instructions` says about the tools of a list whose texts are its own, by tool name."""

    guides: Mapping[str, str]
    contracts: Mapping[str, Callable[[], dict[str, Any]]]
    #: The description and the field texts of each tool that keeps its command's own arguments.
    passthrough: Mapping[str, tuple[str, Mapping[str, str | None]]]


class PublicSurface:
    """Every public tool that the converted commands and one typed table can serve.

    A table with `left_out` has no doors. It names every operation that it leaves out, under the place where a person
    can do that operation, and the check at the start holds the two together.
    """

    def __init__(
        self, operations: Mapping[str, operation_entries.CommandOperations], tools: Mapping[str, WireTool] = TOOLS,
        left_out: Mapping[str, Sequence[str]] | None = None, own_help: ListHelp | None = None,
    ) -> None:
        self.tools: Mapping[str, WireTool] = tools
        #: Operation name -> where a person can do it, for a list without doors. None for a list with doors.
        self.left_out = None if left_out is None else {name: place for place, names in left_out.items() for name in names}
        self.own_help = own_help
        self._schemas: dict[str, str] = {}
        self._renderings: dict[str, tuple[Rendering, ...]] = {
            command: ops.renderings_with_entries() for command, ops in operations.items()
        }
        unclaimed = _door_ops(((c, r) for c, rs in self._renderings.items() for r in rs), tools)
        self.doors = unclaimed if left_out is None else {name: {} for name in DOORS.values()}
        if self.left_out is not None:
            names = {name for ops in unclaimed.values() for name in ops}
            if names != set(self.left_out):
                raise RuntimeError(f"operations with no home and no reason: {sorted(names - set(self.left_out))}; "
                                   f"reasons for no operation: {sorted(set(self.left_out) - names)}")
        self._by_internal: dict[tuple[str, str, str], DoorOp] = {
            (op.command, op.rendering, op.kind): op for ops in self.doors.values() for op in ops.values()
        }
        self._check()

    def _check(self) -> None:
        """Every typed claim and every drop names a real entry, and no entry has two homes."""
        known = {(c, kind) for c, rs in self._renderings.items() for r in rs for kind in r.kinds}
        # A claim with a third part takes one mode of an operation, which is one variant; every mode needs its home.
        variants: dict[tuple[str, str], dict[int, frozenset[Any]]] = {}
        for command, renderings in self._renderings.items():
            for variant in (variant for rendering in renderings for variant in rendering.variants):
                variants.setdefault((command, variant.kind), {})[id(variant)] = frozenset(
                    getattr(constraint, "value", None) for constraint in variant.constraints)
        seen: dict[tuple[str, str], dict[int, str]] = {}
        for tool in self.tools.values():
            for claim in tool.claims:
                pair, mode = claim[:2], claim[2:]
                taken = [key for key, values in variants.get(pair, {}).items() if not mode or mode[0] in values]
                if pair not in known or not taken:
                    raise RuntimeError(f"{tool.name} claims {claim}, which no grouped command carries")
                homes = seen.setdefault(pair, {})
                for key in taken:
                    if key in homes:
                        raise RuntimeError(f"{claim} is claimed by {homes[key]} and {tool.name}")
                    homes[key] = tool.name
        for pair, homes in seen.items():
            if len(homes) != len(variants[pair]):
                raise RuntimeError(f"{pair} has a mode that no tool claims")
        missing = sorted(_DROPPED - known)
        if missing:
            raise RuntimeError(f"dropped entries that no grouped command carries: {missing}")
        for pair in sorted(_ONE_FIELD_READS & known):
            sides = [(rendering.effect, variant.required) for rendering in self._renderings[pair[0]]
                     for variant in rendering.variants if variant.kind == pair[1]]
            if len(set(sides)) != 1 or sides[0][0] != "read" or len(sides[0][1]) != 1:
                raise RuntimeError(f"{pair} is no read that needs exactly one field")

    # --- Listing ----------------------------------------------------------------------------

    def listed_names(self, commands: Iterable[object]) -> tuple[str, ...]:
        """The tool names a surface that serves these commands lists, in discovery order."""
        available = {command.name for command in commands}
        names = [name for name, tool in self.tools.items() if self._served(tool, available)]
        for door in DOORS.values():
            if any(op.command in available for op in self.doors[door].values()):
                names.append(door)
        names.extend(public for command, public in PASSTHROUGH_COMMANDS.items() if command in available)
        return tuple(dict.fromkeys(names))

    @staticmethod
    def _served(tool: WireTool, available: set[str]) -> bool:
        return all(route.command in available for route in tool.routes)

    def operation_fields(self, operation: str) -> frozenset[str]:
        """The names of the arguments that an operation of the write door takes, as a caller of the door spells them. The other
        door can have a preview by the same name, which takes fewer."""
        op = self.doors[DOORS["write"]][operation]
        rendering = next(each for each in self._renderings[op.command] if each.name == op.rendering)
        fields = {field for entry in rendering.variants if entry.kind == op.kind for field in entry.fields}
        return frozenset({*rendering.wire_fields(dict.fromkeys(fields)), "detail"})

    def schema(self, name: str) -> dict[str, Any]:
        """The published input schema of one typed tool of this list."""
        if name not in self._schemas:
            self._schemas[name] = json.dumps(_tool_schema(self.tools[name]))
        return json.loads(self._schemas[name])

    def door_operations(self, door: str, commands: Iterable[object], *, listed: bool = False) -> tuple[DoorOp, ...]:
        """The operations a door serves for these commands; `listed` keeps the ones an agent's listing names.

        A service command's operations stay callable and are left out of every listing.
        """
        # A served command can carry fewer variants than the registry holds (Cloud and remote
        # admission withhold some), so an operation stays only while its variant is served.
        served = {
            command.name: {(rendering.name, kind) for rendering in command.renderings for kind in rendering.kinds}
            for command in commands
            if not listed or command.agent_listed
        }
        return tuple(
            op for op in self.doors[door].values() if (op.rendering, op.kind) in served.get(op.command, ())
        )

    # --- Calls ------------------------------------------------------------------------------

    def resolve(
        self, name: str, arguments: Mapping[str, Any], commands: Sequence[Any], *,
        strict: bool, passthrough: frozenset[str],
    ) -> tuple[Any, dict[str, Any]]:
        """The grouped command and flat arguments that a public call stands for.

        Raises `command_surface.OpError` for a call the surface cannot take. A door call goes
        through its internal rendering, so the rendering's refusal keeps its command.
        """
        from .cli_ops import OpError
        from .governance import kept_secrets

        try:
            return self._resolve(name, arguments, commands, strict=strict, passthrough=passthrough)
        except OpError as error:
            kept_secrets.settle_refused_call(error, arguments)
            raise

    def _resolve(
        self, name: str, arguments: Mapping[str, Any], commands: Sequence[Any], *,
        strict: bool, passthrough: frozenset[str],
    ) -> tuple[Any, dict[str, Any]]:
        from .cli_ops import OpError
        from .command_surface import resolve_command, resolve_invocation

        carried = {key: value for key, value in arguments.items() if key in passthrough}
        body = {key: value for key, value in arguments.items() if key not in passthrough}
        if name in self.tools:
            tool = self.tools[name]
            selected: tuple[Any, dict[str, Any]] | None = None
            try:
                try:
                    wire = tool.model.model_validate(body).model_dump(exclude_none=True)
                except Exception as error:  # noqa: BLE001 - pydantic's ValidationError; its input is withheld below
                    selected = _selected_call(tool, body, commands, translate=True)
                    raise wire_refusal.refusal(
                        name, error, tool=tool, tools=self.tools, note_type=body.get("type"),
                    ) from None
                if blank := _blank_required_title(tool, wire):
                    selected = _selected_call(tool, wire, commands, translate=True)
                    raise _blank_title_refusal(name, tool, blank)
                try:
                    command_name, leaf = tool.translate(wire, _CONTEXT)
                except Refusal as refusal:
                    selected = _selected_call(tool, wire, commands, translate=False)
                    refused = OpError(refusal.code, f"{name}: {refusal.message}",
                                      details={"candidates": list(refusal.candidates)} if refusal.candidates else None)
                    refused.missing_fields = refusal.missing
                    raise refused from None
                command = resolve_command(command_name, commands)
                if command is None:
                    raise OpError("INVALID_OPERATION", f"{name} is not available on this server.")
                selected = (command, leaf)
                # The operation's rules ask for the fields that `completed` adds later, so blanks hold their places here.
                later = _added_later(tool, command_name, leaf)
                leaf = self._checked(name, command, {**dict.fromkeys(later, ""), **leaf}, strict=strict)
                return command, {**{key: value for key, value in leaf.items() if key not in later}, **carried}
            except OpError as error:
                if selected is not None and tool.effect == "write":
                    _carry_save(error, *selected, carried)
                raise
        door = next((effect for effect, label in DOORS.items() if label == name), None)
        if door is None:
            raise OpError("INVALID_OPERATION", f"{name} is not a tool of this server.")
        if self.left_out is not None:
            raise self.door_refusal(name, body)
        moved = body.get("operation")
        if isinstance(moved, str) and moved in _SETTINGS_MOVED:
            self._refuse_moved_settings(name, moved, body.get("arguments"), commands)
        operations = {op.name: op for op in self.door_operations(name, commands)}
        elsewhere = {op.name: other for other in DOORS.values() if other != name
                     for op in self.door_operations(other, commands)}
        shown = [op.name for op in self.door_operations(name, commands, listed=True)]
        operation, fields, tool_fields = _door_call(name, body, operations, elsewhere, shown)
        op = operations[operation]
        nested = {"operation": {"kind": op.kind, **fields}, **tool_fields}
        wire = {**nested, **carried}
        try:
            return resolve_invocation(
                op.rendering, wire, commands, passthrough=passthrough, strict=strict, subject=f"{name} {operation}",
                sibling=elsewhere.get(operation), operation_label=operation,
            )
        except OpError as error:
            if getattr(error, "command", None) is None:
                error.writes = op.effect == "write"
            else:
                error.wire_arguments = wire
            raise

    def read_by_its_one_field(
        self, name: str, arguments: Mapping[str, Any], commands: Sequence[Any], *,
        strict: bool, passthrough: frozenset[str],
    ) -> tuple[Any, dict[str, Any], str] | None:
        """What a refused read can only mean when its one required field came under another name, or None.

        The command, its flat arguments, and the sentence that tells the caller how the name was read. It holds only
        for a read that cannot run without one field, when that field is absent, one unknown name holds a text, and
        every other argument is an option of the operation without a text or a list. The unknown name must add words to
        the field's name or leave some out, as `file_path` does for `path`. Another spelling of a field of this operation
        stays refused, and so does a name that any operation or tool takes, in any case and with any separator, because it
        can mean that one. Only the operations of `_ONE_FIELD_READS` are read this way.
        """
        from .cli_ops import OpError

        if name != DOORS["read"] or self.left_out is not None:
            return None
        operations = {op.name: op for op in self.door_operations(name, commands)}
        try:
            operation, fields, _ = _door_call(
                name, {key: value for key, value in arguments.items() if key not in passthrough}, operations)
        except OpError:
            return None
        op = operations[operation]
        if (op.command, op.kind) not in _ONE_FIELD_READS:
            return None
        rendering = next(r for r in self._renderings[op.command] if r.name == op.rendering)
        variants = [variant for variant in rendering.variants if variant.kind == op.kind]
        spelled = {leaf: wire for wire, leaf in rendering.field_aliases}
        own = {spelled.get(field, field) for variant in variants for field in variant.fields}
        (field,) = variants[0].required
        unknown = [field for field in fields if field not in own]
        if len(unknown) != 1:
            return None
        (asked,) = unknown
        main, value = spelled.get(field, field), fields[asked]
        if main in fields or type(value) is not str or not value.strip():
            return None
        if any(isinstance(other, (str, list, dict)) for key, other in fields.items() if key != asked):
            return None
        given, real = set(query_names.words(asked)), set(query_names.words(main))
        if (not (given < real or real < given) or query_names.readings(asked, sorted(own))
                or tuple(query_names.words(asked)) in self._field_names):
            return None
        named = {main if key == asked else key: other for key, other in fields.items()}
        try:
            command, flat = self.resolve(
                name, {**arguments, "arguments": named}, commands, strict=strict, passthrough=passthrough)
        except OpError:
            return None
        return command, flat, f"Argument {query_names.shown(asked)} was read as {main!r}."

    @functools.cached_property
    def _field_names(self) -> frozenset[tuple[str, ...]]:
        """The words of every name that an operation or a typed tool takes for one of its arguments."""
        names = {synonym for synonym, _ in operation_entries.LEAF_SYNONYMS}
        for rendering in (rendering for renderings in self._renderings.values() for rendering in renderings):
            names.update(rendering.tool_arguments, (wire for wire, _ in rendering.field_aliases),
                         *(variant.fields for variant in rendering.variants))
        for tool in self.tools.values():
            names.update(tool.model.model_fields)
        return frozenset(tuple(query_names.words(name)) for name in names)

    def completes(self, name: str) -> bool:
        """Whether the server writes some of the leaf fields of this tool's calls itself."""
        return name in self.tools and self.tools[name].complete is not None

    def completed(
        self, name: str, arguments: Mapping[str, Any], command: Any, leaf: dict[str, Any], vault_root: Path,
    ) -> dict[str, Any]:
        """The leaf call of `resolve` with the fields that the server writes itself, where the tool has any.

        It reads the memory, so the caller runs it inside the request's authorization, for the first run of a call and
        again for a kept one: the memory may have changed in between.
        """
        if not self.completes(name):
            return leaf
        tool = self.tools[name]
        wire = tool.model.model_validate(dict(arguments)).model_dump(exclude_none=True)
        try:
            return tool.complete(vault_root, wire, leaf)
        except Exception as error:
            if tool.effect == "write":
                _carry_save(error, command, leaf, {})
            raise

    def tool_for(self, operation: str, door: str | None = None) -> str | None:
        """The typed tool of this list that carries an operation of the other list's doors, or None."""
        if operation in _SETTINGS_MOVED:
            return "memory_settings"
        doors = public_surface(FULL_LIST).doors
        wanted = {(op.command, op.kind) for label in DOORS.values() if door in (None, label)
                  if (op := doors[label].get(operation)) is not None}
        return next((tool.name for tool in self.tools.values()
                     for claim in tool.claims if claim[:2] in wanted), None)

    def without_a_tool(self, operation: object) -> str:
        """Where a person can do an operation that this list leaves out, in words."""
        place = (self.left_out or {}).get(operation) if isinstance(operation, str) else None
        return f"This app has no tool for it. {place or 'Use the tools that this app lists.'}"

    def door_refusal(self, door: str, body: Mapping[str, Any]) -> Exception:
        """The refusal of a door call from an app whose list has no doors. The call runs nothing."""
        from .cli_ops import OpError

        operation = body.get("operation")
        tool = self.tool_for(operation, door) or self.tool_for(operation) if isinstance(operation, str) else None
        way = f"Use {tool} for it." if tool is not None else self.without_a_tool(operation)
        refusal = OpError("INVALID_OPERATION", f"Nothing ran. {way} {REFRESH_THE_LIST}",
                          details={"candidates": [tool]} if tool is not None else None)
        refusal.writes = door == DOORS["write"]
        return refusal

    def _refuse_moved_settings(
        self, door: str, operation: str, arguments: Any, commands: Sequence[Any]
    ) -> None:
        """Refuse a settings operation that moved to `memory_settings`, with its mapped retry.

        The refusal is raised as the `memory_settings` command's own, so the retry is spelled
        as a `memory_settings` call. A `settings.set` or `settings.clear` carrying a valid
        `expected_revision` seeds the session guard with it, exactly as a show would have
        recorded it.
        """
        from . import memory_settings as memory_settings_module
        from .cli_ops import OpError
        from .command_surface import mcp_session_id, resolve_command

        command_name, rendering_name, kind = _SETTINGS_MOVED[operation]
        command = resolve_command("memory_settings", commands)
        if command is None:
            # A surface that withholds the settings command refuses the moved operation plainly.
            refusal = OpError("INVALID_OPERATION", f"{door} has no operation {operation!r}.")
            refusal.writes = door == DOORS["write"]
            raise refusal
        retry_call = memory_settings_module.removed_op_retry(operation, arguments)
        if operation in ("settings.set", "settings.clear"):
            import json

            fields = arguments
            if isinstance(fields, str):
                try:
                    fields = json.loads(fields)
                except ValueError:
                    fields = {}
            if isinstance(fields, dict):
                memory_settings_module.seed(mcp_session_id(), fields.get("expected_revision"))
        rendering = next(
            (item for item in self._renderings.get(command_name, ()) if item.name == rendering_name),
            None,
        )
        refusal = OpError(
            "SETTINGS_OPERATION_MOVED",
            "This is now done with memory_settings.",
            details={"retry_call": retry_call, "retryable": True},
        )
        refusal.command = command
        refusal.arguments = {}
        refusal.rendering = rendering
        refusal.wire_arguments = {"operation": {"kind": kind}}
        raise refusal

    def _checked(
        self, name: str, command: Any, leaf: dict[str, Any], *, strict: bool, stored_fields: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        """The leaf call after the grouped command's own argument rules and types accept it."""
        from .cli_ops import OpError
        from .command_surface import _type_errors, mcp_call_arguments

        operations = operation_entries.OPERATIONS.get(command.name)
        skip = ""
        if operations is not None:
            skip = operations.selector or ""
            action = leaf.get(operations.selector) if operations.selector else None
            entry = next((e for e in operations.entries if operations.selector is None or e.matches(action, leaf)), None)
            if entry is None:
                raise OpError("INVALID_OPERATION", f"{name} has no operation for {operations.selector}={action!r}.")
            fields = {key: value for key, value in leaf.items() if key not in {operations.selector, "response_detail"}}
            other_defaults = (fields.keys() - entry.fields) & stored_fields
            if other_defaults:
                # The MCP wrapper supplied defaults for inactive operations before custody kept the full leaf.
                defaults = mcp_call_arguments(command, 2 if command.needs_schema else 1, {})
                for key in other_defaults & defaults.keys():
                    if type(fields[key]) is type(defaults[key]) and fields[key] == defaults[key]:
                        del fields[key]
            command.argument_rules.validate(entry.action, fields)
            unexpected = sorted(key for key, value in fields.items() if value is not None and key not in entry.fields)
            missing = sorted(operation_entries.missing_boundary_fields(entry.action, entry.required, fields))
            if unexpected or missing:
                raise self._unfit(name, unexpected, missing)
        wrong = _type_errors(command, leaf, skip=skip, strict=strict)
        if wrong:
            raise OpError("INVALID_ARGUMENT", f"wrong type in {name}: {'; '.join(wrong)}")
        return leaf

    def _unfit(self, name: str, unexpected: Sequence[str], missing: Sequence[str]) -> Exception:
        """One refusal for the leaf fields that the grouped command's operation does not take or lacks.

        The grouped command names a field its own way (`item_id`); the refusal names it as the typed
        tool does (`record`), and drops one the tool never takes, because the server derives it.
        """
        from .cli_ops import OpError

        tool = self.tools[name]

        def own(leaf: str) -> str | None:
            wire = tool.wire_field(leaf)
            # A field the caller sent in the tool's rare-settings bag keeps the bag's path.
            return wire if wire in tool.model.model_fields else tool.bag_path(leaf)

        no = [wire for leaf in unexpected if (wire := own(leaf))]
        needs = [wire for leaf in missing if (wire := own(leaf))]
        parts = []
        if no:
            parts.append(f"{wire_refusal.names(no)} {'does' if len(no) == 1 else 'do'} not go with the other arguments of this call.")
        if needs:
            parts.append(f"{wire_refusal.names(needs)} {'is' if len(needs) == 1 else 'are'} required for this call.")
        refusal = OpError("INVALID_ARGUMENT" if unexpected else "MISSING_ARGUMENT",
                          f"{name}: {' '.join(parts) or 'the call does not fit one operation of this tool.'}")
        refusal.remediation = None
        refusal.writes = tool.effect == "write"
        return refusal

    # --- Spelling ---------------------------------------------------------------------------

    def spell(self, command: str, arguments: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        """The tool and arguments that carry a grouped-command call. Raises ValueError when none does."""
        if command in PASSTHROUGH_COMMANDS:
            return PASSTHROUGH_COMMANDS[command], dict(arguments)
        if command in self.tools:
            # Guidance names a typed tool by the preferred name of its grouped command: search_memory, create_note.
            command = self.tools[command].routes[0].command
        for tool in self.tools.values():
            wire = tool.spell(command, arguments)
            if wire is not None:
                return tool.name, wire
        for rendering in self._renderings.get(command, ()):
            selector = rendering.selector
            kind = arguments.get(selector) if selector else None
            fields = {key: value for key, value in arguments.items() if key != selector}
            named = _KIND_OF_CALL[command](arguments) if command in _KIND_OF_CALL else None
            variant = next(
                (entry for entry in rendering.variants
                 if (entry.kind == named if named is not None else selector is None or entry.action == kind)
                 and all(replace(item, implied=False).matches(fields) for item in entry.constraints)),
                None,
            )
            op = None if variant is None else self._by_internal.get((command, rendering.name, variant.kind))
            if op is None:
                continue
            tool_fields = rendering.take_tool_arguments(fields)
            if op.door == DOORS["write"] and "response_detail" in fields:
                # The write door carries the reply detail beside `operation`, not inside `arguments`.
                tool_fields["response_detail"] = fields.pop("response_detail")
            wire = {"operation": op.name, **({"arguments": rendering.wire_fields(fields)} if fields else {})}
            if "response_detail" in tool_fields:
                wire["detail"] = tool_fields["response_detail"]
            return op.door, wire
        selector = (operation_entries.OPERATIONS.get(command) or _ops_of(command))
        refusal = ValueError if self.left_out is None else operation_entries.LeftOutOperation
        raise refusal(f"no public tool carries {command} {arguments.get(getattr(selector, 'selector', None))!r}")

    def carries(self, command: str) -> bool:
        """Whether some public tool stands for this grouped command."""
        return (command in PASSTHROUGH_COMMANDS or command in self._renderings
                or any(route.command == command for tool in self.tools.values() for route in tool.routes))

    def authored_command(self, tool: str, arguments: Mapping[str, Any]) -> str | None:
        """The grouped command that an authored route names by a typed tool's name, or None.

        Guidance authors a route as a grouped call, and the grouped catalog names a command by the
        typed tool's name (`edit_note`, `create_note`, `search_memory`). A route whose arguments
        the typed tool already takes is spelled, and stays as it is.
        """
        wire = self.tools.get(tool)
        if wire is None or set(arguments) <= set(wire.model.model_fields):
            return None
        return wire.routes[0].command

    def tools_for(self, command: str, effect: Effect | None = None) -> tuple[str, ...]:
        """The tools that carry some operation of a grouped command, one side if asked."""
        if command in PASSTHROUGH_COMMANDS:
            return (PASSTHROUGH_COMMANDS[command],)
        names = [t.name for t in self.tools.values()
                 if any(r.command == command for r in t.routes) and effect in (None, t.effect)]
        for side, door in DOORS.items():
            if effect in (None, side) and any(op.command == command for op in self.doors[door].values()):
                names.append(door)
        if names:
            return tuple(dict.fromkeys(names))
        # A rendered command lists its carriers; only a command without renderings
        # is listed under its own spelling.
        return () if self._renderings.get(command) else (command,)

    def unspell(self, tool: str, arguments: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
        """The grouped command and flat arguments that a public call stands for, or None.

        It checks which operation the call names, and nothing about the operation's own fields:
        the grouped command's argument rules do that when the call runs.
        """
        if tool in PASSTHROUGH_COMMANDS.values():
            command = next(c for c, public in PASSTHROUGH_COMMANDS.items() if public == tool)
            return command, dict(arguments)
        if tool in self.tools:
            wire = self.tools[tool]
            try:
                body = wire.model.model_validate(dict(arguments)).model_dump(exclude_none=True)
                return wire.translate(body, _CONTEXT)
            except Exception:  # noqa: BLE001 - any refusal means this call stands for no grouped call
                return None
        if tool in DOORS.values():
            ops = self.doors[tool]
            try:
                operation, fields, tool_fields = _door_call(tool, dict(arguments), ops)
            except Exception:  # noqa: BLE001 - a malformed door call stands for no grouped call
                return None
            op = ops[operation]
            rendering = next(r for r in self._renderings[op.command] if r.name == op.rendering)
            try:
                fields = rendering.leaf_fields(op.kind, fields)
            except ValueError:
                return None
            variant = rendering.variant_for(op.kind, fields)
            if variant is None:
                return None
            return op.command, {**rendering.selected_arguments(variant, fields), **tool_fields}
        return None


def spelled(command: Any, arguments: Mapping[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """The public tool and its arguments that carry this call of the command's leaf, or None where no tool does.

    An argument at the leaf's default is left out, because a caller of the tool would not have sent it. The one that
    selects the operation stays, because the tool is found by it.

    A tool has no words for some values, such as the version of the page that the caller read or the draft that somebody
    reviewed. It does not carry a call that has one of these, because who follows its words would leave out what was to be
    checked. A page id in ``note`` says the version too.

    The dispatcher writes the defaults of an edit into its operation, which no tool says. So both calls are compared as the
    dispatcher makes them.
    """
    defaults = {name: field.default for name, field in inspect.signature(command.leaf).parameters.items()}
    defaults.pop(getattr(_ops_of(command.name), "selector", None), None)
    given = {name: value for name, value in arguments.items() if name not in defaults or value != defaults[name]}
    surface = public_surface()
    try:
        name, wire = surface.spell(command.name, given)
        # A tool reads its words without validation: the call has passed its own, and may hold files that are open by now.
        tool = surface.tools.get(name)
        said = surface.unspell(name, wire) if tool is None else tool.translate(dict(wire), _CONTEXT)
        back = {} if said is None else said[1]
        if command.name == "edit_memory":
            from .edit_operations import normalize_edit_surface_arguments

            given, back = normalize_edit_surface_arguments(given), normalize_edit_surface_arguments(back)
    except Exception:  # noqa: BLE001 - words that a tool cannot read again carry no call
        return None, {}
    return (name, wire) if _comes_back(given, back) else (None, {})


def _comes_back(given: Mapping[str, Any], back: Mapping[str, Any]) -> bool:
    """Whether the call ``back``, read from the words of a tool, has every value of the ``given`` one."""
    return all(
        value is None or (_comes_back(value, back[name]) if isinstance(value, Mapping) and isinstance(back.get(name), Mapping)
                          else back.get(name) == value)
        for name, value in given.items())


def _ops_of(command: str):
    return operation_entries.register_operations(command)


#: The one required text field of a typed save whose blank value the writers refuse after the call is kept
#: (`INVALID_NOTE`, `INVALID_SOURCE`). A blank value says no more than an absent one, so it is refused the same way.
_TITLE = "title"


def _blank_required_title(tool: WireTool, wire: Mapping[str, Any]) -> list[str]:
    """`[title]` when the tool requires a `title` and the call sent it empty or whitespace only."""
    field = tool.model.model_fields.get(_TITLE)
    value = wire.get(_TITLE)
    return [_TITLE] if field is not None and field.is_required() and isinstance(value, str) and not value.strip() else []


def _blank_title_refusal(name: str, tool: WireTool, blank: list[str]) -> Any:
    """`MISSING_ARGUMENT` naming each blank required field, as the refusal of an absent one does."""
    from .cli_ops import OpError

    refusal = OpError(
        "MISSING_ARGUMENT",
        f"{name}: {wire_refusal.names(blank)} {'is' if len(blank) == 1 else 'are'} required, and the call sent it empty.",
    )
    refusal.remediation = None
    refusal.writes = tool.effect == "write"
    return refusal


def _selected_call(
    tool: WireTool, call: Mapping[str, Any], commands: Sequence[Any], *, translate: bool,
) -> tuple[Any, dict[str, Any]] | None:
    """The grouped command and leaf fields that a refused typed call selects, or None when its route is unclear.

    A call the wire model refused is first read by the tool's own translation, which is pure: it names the route
    the call selects or raises, and a raise falls back to the tool's reading of a refused call.
    """
    from .command_surface import resolve_command

    if translate:
        try:
            command_name, leaf = tool.translate(dict(call), _CONTEXT)
        except Exception:  # noqa: BLE001 - an unvalidated call may fail anywhere in translation
            pass
        else:
            command = resolve_command(command_name, commands)
            return None if command is None else (command, leaf)
    selected = tool.refused_call(call)
    command = None if selected is None else resolve_command(selected[0], commands)
    return None if command is None else (command, selected[1])


def _added_later(tool: WireTool, command: str, leaf: Mapping[str, Any]) -> frozenset[str]:
    """The leaf fields of a translated call that the tool's `complete` step adds."""
    if tool.complete is None:
        return frozenset()
    return next((route.derived for route in tool.routes
                 if route.command == command and all(leaf.get(key) == value for key, value in route.when.items())), frozenset())


def _carry_save(error: Exception, command: Any, leaf: dict[str, Any], carried: Mapping[str, Any]) -> None:
    """Carry a refused covered save's grouped command, so its refusal is authorized and then kept.

    `RenderedRefusalMiddleware` answers it after authorization and hands it to the write-intake seam's exit
    writer (`write_intake_kept.keep_exit`). A call that is no covered save keeps today's early refusal, and so does
    a preview, which saves nothing.
    """
    from .commands import invocation_previews_write, save_custody

    try:
        previews = leaf.get("validate_only") is True or invocation_previews_write(command, leaf)
        saves = not previews and save_custody(command, leaf) is not None
    except Exception:  # noqa: BLE001 - an unreadable refused call keeps today's early refusal
        saves = False
    if not saves:
        return
    operations = operation_entries.register_operations(command.name)
    selector = operations.selector if operations is not None else None
    flat = dict(carried)
    if selector is not None and isinstance(leaf.get(selector), str):
        flat[selector] = leaf[selector]
    error.command = command
    error.arguments = flat
    error.kept_leaf = leaf


def _door_call(
    door: str, body: Mapping[str, Any], operations: Mapping[str, DoorOp], elsewhere: Mapping[str, str] | None = None,
    shown: Sequence[str] | None = None,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """The operation name, its fields and the tool-level fields of one door call.

    `elsewhere` maps an operation of the other door to that door, so a read sent to the write door
    (or the reverse) is refused with the tool that serves it. `shown` names the operations that a
    refusal may suggest, so a misspelt call never teaches a service operation.
    """
    from .cli_ops import OpError

    writes = door == DOORS["write"]
    extra = sorted(set(body) - {"operation", "arguments", *({"detail"} if writes else set())})
    operation = body.get("operation")
    if extra or not isinstance(operation, str):
        problems = [] if isinstance(operation, str) else ["operation must name one of its operations"]
        if extra:
            problems.append(f"{', '.join(extra)} {'is not a field' if len(extra) == 1 else 'are not fields'} "
                            "of this tool, and an operation's own fields go inside arguments")
        fields = "operation, arguments and detail" if writes else "operation and arguments"
        refusal = OpError("INVALID_ARGUMENT", f"{door} takes {fields}; {'; '.join(problems)}.")
        refusal.writes = writes
        raise refusal
    if operation not in operations:
        suggested = operations if shown is None else shown
        served_by = (elsewhere or {}).get(operation)
        refusal = OpError("INVALID_OPERATION",
                          f"{operation} is an operation of {served_by}." if served_by
                          else f"{door} has no operation {operation!r}.",
                          details=None if served_by else {
                              "candidates": get_close_matches(operation, sorted(suggested), n=5)
                              or sorted(suggested)[:5]})
        refusal.writes = writes
        raise refusal
    fields = body.get("arguments")
    problem = None
    if isinstance(fields, str):
        try:
            fields = json.loads(fields)
        except ValueError:
            problem = "arguments is not valid JSON."
    if fields is None:
        fields = {}
    if problem is None and not isinstance(fields, dict):
        problem = "arguments must be an object."
    elif problem is None and "kind" in fields:
        # `kind` is the operation's own discriminator; an argument of that name would pick another operation.
        problem = "`kind` is not an argument; the operation name selects it."
    if problem is not None:
        refusal = OpError("INVALID_ARGUMENT", f"{door} {operation}: {problem}")
        refusal.writes = writes
        raise refusal
    tool_fields = {"response_detail": body["detail"]} if body.get("detail") is not None else {}
    return operation, fields, tool_fields


# --- Help -------------------------------------------------------------------------------------


_IMPORT_GUIDE = (
    "Send a folder to a personal server as one archive, in three steps, from a client that can run a shell command or has a networked sandbox. "
    "A client with neither cannot: tell the person to stage the folder with the skill's import steps. Evermatter Cloud refuses lane `import`; its folders go through the skill's Cloud import steps or the person's Home page. "
    "1. From the folder's parent, pack the folder as one tar or zip archive, and take its SHA-256, "
    "exact size in bytes and file name. "
    "2. Call upload_files with lane `import`, that expected_sha256, `size_bytes` and `filename`, then send the archive "
    "with the skill's upload block, giving it the reply's `send.url` and `send.ticket`, the archive's path, lane `import` and its file name. "
    "The block sends a larger archive in parts by itself. "
    "The ticket is a secret: never show it to the person. "
    "3. Call manage_memory with operation `imports.file` and arguments `{\"upload\": \"<ticket>\"}`, using the ticket of step 2, "
    "and repeat it until `filing` is `done`. A repeat, or a call that was cut short, carries on the same import and unpacks nothing again. "
    "A refused archive names the member and leaves nothing unpacked."
)
_FILE_GUIDE = (
    "Keep one file as its original bytes. Holding the file as an attachment? Pass it in `files` of "
    "save_source (an original, with a title) or save_evidence (proof, with scope and category) — no upload needed. "
    "Keep one file on your disk in two steps; several files at once and an archive import keep the upload_files "
    "steps below. Call save_source or save_evidence "
    "with `upload={path}`, the file's absolute path, and the save's usual arguments, then send the file with the "
    "skill's upload block, giving it the reply's `send.url` and `send.ticket` and the file's path. The block sends the file, "
    "in parts when it is large, and the file is saved on arrival with the call's arguments. It prints the server's answer: "
    "repeat that answer's `outcome` to the person. A skill that expects a command in the reply is out of date: the plugin needs an update. "
    "With no shell or no such skill, read_instructions topic `upload-block` says what keeps the file instead. "
    "If your client blocks the shell before the block runs, say: 'I couldn't save the file because this client blocked the upload.' "
    "That send was refused, so send neither the file nor its text in another way yourself. Add only that the person can add it on their "
    "own: through `home_url` where the reply has it, or by a page link if they ask for one. "
    "If the outcome is unknown or an earlier attempt may have saved the file, read `inspect_memory` operation "
    "`uploads.status` with the reply's `diagnostics.status` before you answer. Leave out the steps "
    "and the file's hash and size. "
    "Do not measure or hash the file yourself. "
    "The ticket is a secret: never show it to the person. "
    "Only when an older server refuses the `upload` argument, keep it in steps instead: call upload_files with "
    "`expected_sha256`, `size_bytes`, `filename`, and lane `source` (an original) or `evidence` (proof), send "
    "the bytes with the skill's upload block and the reply's `send` values, then call "
    "save_source or save_evidence with the returned `file` handle in `files`. A file larger than one request "
    "is sent in parts. "
    "The save's receipt proves the file is kept: check its `hash` against the file's digest before you tell "
    "the person it is saved. "
)
#: Teaching that read_instructions adds to a topic whose use takes more than its arguments show.
_GUIDES = {"upload_files": f"{_FILE_GUIDE}{_IMPORT_GUIDE}", "imports.file": _IMPORT_GUIDE}


def _curation_examples() -> list[dict[str, Any]]:
    from .curation_examples import examples

    return examples()


def _import_contract() -> dict[str, Any]:
    from .collection_store.importer import contract

    return contract()


def _import_examples() -> list[dict[str, Any]]:
    """Two worked calls: preview a Markdown table with its own total, then start the same import."""
    request = {
        "source_ref": "<the Evidence path that save_evidence returned>",
        "format": "markdown-table",
        "mapping": {
            "table": 0,
            "fields": {"ref": "Ref", "entry_date": {"from": "Date", "type": "date"}, "entry_date_text": "Date",
                       "amount": {"from": "Amount", "type": "number"}},
            "on_invalid": "skip",
            "coverage": {name: {"classification": None} for name in ("Ref", "Date", "Amount")},
        },
    }
    return [
        {"name": "preview a Markdown table and check its total", "tool": "inspect_memory",
         "call": {"operation": "records.import", "arguments": {
             "collection": "<collection>",
             "import_request": {"mode": "preview", **request, "check_sum": {"field": "amount"}}}}},
        {"name": "start the import, then poll with status until the job is complete", "tool": "manage_memory",
         "call": {"operation": "records.import", "arguments": {
             "collection": "<collection>", "import_request": {"mode": "start", **request}}}},
    ]


def _refresh_contract() -> dict[str, Any]:
    from .source_refresh import contract

    return contract()


def _delivery_contract() -> dict[str, Any]:
    from .list_delivery import contract

    return contract()


def _image_features() -> dict[str, Any]:
    from .image_view import features

    return features()


#: Worked examples that read_instructions adds to an operation whose argument is a whole plan.
_EXAMPLES = {"curation.propose": _curation_examples, "records.import": _import_examples}
#: A contract that read_instructions adds to an operation whose arguments live in a nested request.
_CONTRACTS = {"records.import": _import_contract, "media.image": _image_features,
              "records.refresh_source": _refresh_contract, "records.deliver_list": _delivery_contract}


#: How a thing that ends is dated and changed, for a client that has no skill (OpenSpec warn-before-things-end).
_THING_THAT_ENDS = {
    "add_plan_item": (
        "Give a thing that ends, such as a voucher, two days: window_end, the day to act by, and last_day, or the plan's "
        "own due field, its last day. They are the same day unless it must be booked or asked for first. If it must be booked "
        "and nothing says how early, choose a window_end at least two weeks before the end, or today if that has passed, and "
        "say in the answer and in body that you chose it. Invent no other date. Put the thing in the person's words, "
        "its true last day and, for a gift, who gave it in the title. Say in body how long before the end to act, and "
        "where that comes from. Save the item before any picture. With a calendar connected, add an entry on that date "
        "too, never in place of the item. If the picture fails, say so in the answer and in body. If the item still "
        "fails after a correction, say that nothing warns yet and name the last day."
    ),
    "edit_plan_item": (
        "When a thing that ends is extended, change in one call the last day in the title and in last_day, or the plan's own "
        "due field, also if that was empty, a waiting status to an open one, and window_end: as long before the new last "
        "day as the item's text names, else as the old day to act by was before the old last day. body replaces the whole "
        "text: read the item, and send the old text, "
        "the old last day included, with the new line. To put an item off to a day, write the day to deferred_until, "
        "or to the field that the plan's follow_up names for it, and leave the item's date. A plan without such a field "
        "gets it from that write. Never add window_start for it. Never settle an item from its date."
    ),
}


def _plan_argument_help(topic: str, arguments: dict[str, Any], vault_root: Path | None) -> None:
    """Describe the caller's registry choices without changing the validators or shared listing."""
    from .planning import COMMITMENT_FIELD, inbox_way
    from .planning_values import PlanningValues
    from .structured_collections import PLAN_REF_PREFIX

    registry = PlanningValues(vault_root)
    try:
        fields = {name: registry.values(name) for name in registry.fields()}
    except (OSError, UnicodeError):
        registry = PlanningValues(None)
        fields = {name: registry.values(name) for name in registry.fields()}
    field_schemas = {
        name: {"description": f"Declared {name} values: {', '.join(values)}."}
        for name, values in fields.items()
    }
    parent_rules = []
    for kind in fields["kind"]:
        parents = registry.find("kind", kind).attributes["parents"]
        allowed = ", ".join(dict.fromkeys(parents)) if parents else "no parent"
        parent_rules.append(f"{kind}: {allowed}")
    # A vault entry can take `agreed` from every commitment value; the help then says nothing about the inbox.
    agreed = next(
        (name for name in fields[COMMITMENT_FIELD] if registry.find(COMMITMENT_FIELD, name).attributes.get("agreed")), None,
    )
    way = None if agreed is None else inbox_way(registry, {"lifecycle": "active", COMMITMENT_FIELD: agreed})
    inbox = "" if way is None else (
        f"Without a parent, save a commitment with {COMMITMENT_FIELD} {agreed}, horizon {way[0]} and status "
        f"{' or '.join(way[1])}, and its dates in window_start and window_end. "
    )
    field_schemas["parent"] = {
        "description": (
            f"Use a {PLAN_REF_PREFIX}<collection-id>/<item-key> reference in the same collection. "
            f"An active committed item requires a parent if its kind takes one. {inbox}Otherwise, a kind that takes a "
            "parent can omit it. Active items need active parents. Parent and child must agree when both name an area. "
            "Areas take neither a parent nor an area. Parent links cannot form a cycle. "
            "Parent kinds by child kind: " + "; ".join(parent_rules) + "."
        ),
    }
    key = "item" if topic == "add_plan_item" else "changes"
    source = (
        "Shipped values only. Vault values are unavailable."
        if registry.dependency[0] != "effective" else "Values from the active Planning registry."
    )
    arguments[key].update(
        description=f"{source} Set dates with window_start and window_end. {_THING_THAT_ENDS[topic]}",
        properties=field_schemas,
    )
    if "status" in arguments:
        arguments["status"]["description"] = (
            field_schemas["status"]["description"] + " Valid moves depend on the item's current state."
        )


def help_for(topic: str | None, commands: Sequence[Any], *, vault_root: Path | None = None) -> dict[str, Any]:
    """The arguments and one example of a tool, a door or one door operation, from the tables that route it."""
    from .cli_ops import OpError

    surface = public_surface()
    listed = surface.listed_names(commands)
    own = surface.own_help
    if topic is None and surface.left_out is not None:
        return {"topics": list(listed)}
    if topic is None:
        return {"topics": list(listed), "doors": {
            door: sorted({op.name.split(".")[0] for op in surface.door_operations(door, commands, listed=True)})
            for door in (d for d in DOORS.values() if d in listed)
        }}
    if topic in surface.tools and topic in listed:
        tool = surface.tools[topic]
        arguments = surface.schema(topic)["properties"]
        if topic in ("add_plan_item", "edit_plan_item"):
            _plan_argument_help(topic, arguments, vault_root)
        guide = dismissal_help() if topic == SETTLE_CALL else (_GUIDES if own is None else own.guides).get(topic)
        contract = None if own is None else own.contracts.get(topic)
        return {"tool": topic, "arguments": arguments,
                **({"example": dict(tool.example)} if tool.example else {}),
                **({"guide": guide} if guide else {}), **({"contract": contract()} if contract else {})}
    passthrough = next((command for command in commands
                        if PASSTHROUGH_COMMANDS.get(command.name) == topic and topic in listed), None)
    if passthrough is not None:
        # A passthrough tool keeps its grouped command's own arguments, so its table is the command's.
        texts = {param.name: param.help for param in passthrough.params} if own is None else own.passthrough[topic][1]
        return {"tool": topic,
                "arguments": {param.name: {**({"description": text} if (text := texts.get(param.name)) else {}),
                                           **({"enum": list(param.choices)} if param.choices else {})}
                              for param in passthrough.params},
                "required": [param.name for param in passthrough.params if param.required]}
    if topic in DOORS.values() and topic in listed:
        ops = surface.door_operations(topic, commands, listed=True)
        areas: dict[str, list[str]] = {}
        for op in ops:
            area, action = op.name.split(".", 1)
            areas.setdefault(area, []).append(action)
        return {"tool": topic, "operations": areas,
                "next": "read_instructions(topic='<area>.<action>') lists one operation's arguments."}
    served = [op for door in DOORS.values() for op in surface.door_operations(door, commands, listed=True)
              if op.name == topic]
    if len(served) == 1:
        return _door_help(surface, served[0], commands)
    if served:
        # An operation that both doors carry reads on one and writes on the other: show each its own arguments,
        # and its teaching once.
        return {"operation": topic, "tools": [_door_help(surface, op, commands, teach=False) for op in served],
                **_teaching(topic)}
    if surface.left_out is not None and (tool_name := surface.tool_for(topic)) is not None:
        # A skill or a saved note can name an operation of the other list: explain the tool that does it here.
        return help_for(tool_name, commands, vault_root=vault_root)
    if surface.left_out is not None and topic in surface.left_out:
        return {"operation": topic, "note": surface.without_a_tool(topic)}
    if file_routes.asks_about_sending(topic):
        # An upload reply names the block, so an app without the skill asks here for it.
        from . import cloud_cell, local_uploads
        from .governance.principal import effective_principal

        return file_routes.guide(home=file_routes.home_url() if cloud_cell.cloud_mode_enabled() else None,
                                 local=local_uploads.kind(effective_principal()) is not None)
    names = sorted({*listed, *(op.name for door in DOORS.values()
                               for op in surface.door_operations(door, commands, listed=True))})
    raise OpError("INVALID_OPERATION", f"{topic!r} is not a tool or an operation of this server.",
                  details={"candidates": get_close_matches(topic, names, n=5) or list(listed)[:5]})


def _teaching(name: str) -> dict[str, Any]:
    """What read_instructions adds to an operation beyond its arguments: a guide, a contract and worked examples."""
    return {**({"guide": _GUIDES[name]} if name in _GUIDES else {}),
            **({"contract": _CONTRACTS[name]()} if name in _CONTRACTS else {}),
            **({"examples": _EXAMPLES[name]()} if name in _EXAMPLES else {})}


def _door_help(surface: PublicSurface, op: DoorOp, commands: Sequence[Any], *, teach: bool = True) -> dict[str, Any]:
    from .operation_schema import operation_schema

    command = next(c for c in commands if c.name == op.command)
    rendering = next(r for r in command.renderings if r.name == op.rendering)
    # The leaf's annotations are strings (postponed evaluation), so resolve them before they become a schema.
    hints = typing.get_type_hints(command.leaf, include_extras=True)
    parameters = {name: parameter.replace(kind=inspect.Parameter.KEYWORD_ONLY,
                                          annotation=hints.get(name, parameter.annotation))
                  for name, parameter in inspect.signature(command.leaf).parameters.items()
                  if name in {p.name for p in command.params}}
    branches = operation_schema(rendering, parameters)["oneOf"]
    branch = dict(zip(rendering.kinds, branches, strict=True))[op.kind]
    properties = {key: value for key, value in branch.get("properties", {}).items() if key != "kind"}
    required = [key for key in branch.get("required", []) if key != "kind"]
    result: dict[str, Any] = {"tool": op.door, "operation": op.name, "arguments": properties, "required": required}
    if "description" in branch:
        result["note"] = branch["description"]
    if "anyOf" in branch:
        result["alternatives"] = [_without_kind(alternative) for alternative in branch["anyOf"]]
        if not properties:
            # Every field sits in an alternative, so the first one shows what a call looks like.
            required = result["alternatives"][0].get("required", [])
            result.setdefault("note", "Send the fields of one alternative as `arguments`.")
    result["example"] = {"operation": op.name, "arguments": {key: f"<{key}>" for key in required}}
    return {**result, **(_teaching(op.name) if teach else {})}


def _without_kind(alternative: Mapping[str, Any]) -> dict[str, Any]:
    """An alternative as door `arguments` read it: the operation name carries `kind`, so it is no argument."""
    properties = {key: value for key, value in alternative.get("properties", {}).items() if key != "kind"}
    required = [key for key in alternative.get("required", []) if key != "kind"]
    return {**{key: value for key, value in alternative.items() if key not in {"properties", "required"}},
            "properties": properties, **({"required": required} if required else {})}


# --- Published schemas ----------------------------------------------------------------------------


def _without_titles(node: Any) -> Any:
    if isinstance(node, dict):
        return {key: _without_titles(value) for key, value in node.items()
                if not (key == "title" and isinstance(value, str))}
    if isinstance(node, list):
        return [_without_titles(item) for item in node]
    return node


def _tool_schema(tool: WireTool) -> dict[str, Any]:
    from .command_surface import compact_input_schema
    from .edit_operations import inline_schema

    schema = _without_titles(inline_schema(tool.model.model_json_schema()))
    schema.pop("additionalProperties", None)  # an unknown field is refused at the call; the schema need not say so
    return with_texts(compact_input_schema(schema), tool.texts)


def with_texts(schema: dict[str, Any], texts: Mapping[str, str | None]) -> dict[str, Any]:
    """The schema with the description of each named field (`files[].tracks`) replaced, or taken away for None."""
    for path, text in texts.items():
        nodes: list[dict[str, Any]] = [schema]
        for step in path.split("."):
            name = step.removesuffix("[]")
            nodes = [node["properties"][name] for node in _alternatives(nodes) if name in node.get("properties", {})]
            if step.endswith("[]"):
                nodes = [node["items"] for node in _alternatives(nodes) if isinstance(node.get("items"), dict)]
        if not nodes:
            raise RuntimeError(f"a field text names {path}, which the schema does not have")
        for node in nodes:
            node.pop("description", None)
            if text is not None:
                node["description"] = text
    return schema


def _alternatives(nodes: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The nodes, and the alternatives that each offers."""
    found: list[dict[str, Any]] = []
    for node in nodes:
        found.append(node)
        found.extend(_alternatives([*node.get("anyOf", ()), *node.get("oneOf", ())]))
    return found


def door_schema(door: str, operations: Sequence[DoorOp]) -> dict[str, Any]:
    writes = door == DOORS["write"]
    properties: dict[str, Any] = {
        "operation": {"type": "string", "enum": [op.name for op in operations],
                      "description": (
                          "Which change to make, such as records.create." if writes
                          else "Which read to run, such as records.describe."
                      )},
        "arguments": {"type": "object", "description": "The operation's fields."},
    }
    if writes:
        properties["detail"] = {"type": "string", "enum": ["compact", "full"]}
    return {"type": "object", "properties": properties, "required": ["operation"]}


_DOOR_TEXT = {
    "read": ("Inspect memory",
             "Read what no other tool covers, such as files, schema, sharing rules, imports, connections, media, collections and plans. "
             "For \"what did you keep today?\" or \"did you save X last week?\" run saves.on_day even if search missed. "
             "read_instructions gives an operation's arguments."),
    "write": ("Manage memory",
              "Change files (a skill's page and its reference files), schema, sharing, imports, repairs, "
              "connections, media, or collection "
              "and plan structure when no other tool fits. "
              "Pull new items from a connected service such as a listening history, or send a list to one "
              "(records.refresh_source, records.deliver_list). "
              "Preview with the matching inspect_memory operation."),
}


@functools.cache
def _published_tool_type() -> type:
    from fastmcp.tools import FunctionTool

    class PublishedTool(FunctionTool):
        def get_meta(self):  # type: ignore[override]
            # FastMCP stamps `_meta.fastmcp.tags: []` on every tool: 31 bytes that a client resends each turn.
            meta = super().get_meta()
            if meta.get("fastmcp") == {"tags": []}:
                del meta["fastmcp"]
            return meta or None

    return PublishedTool


def build_tools(commands: Sequence[Any], tool_list: str = FULL_LIST) -> dict[str, Any]:
    """The FunctionTools that discovery lists for the typed tools and doors of one list."""
    from mcp.types import ToolAnnotations

    from .command_surface import OPEN_WORLD_OPS, PUBLIC_SITE_READS

    surface = public_surface(tool_list)
    listed = surface.listed_names(commands)
    tools: dict[str, Any] = {}

    def handler(**_: object):
        # Middleware rewrites every public call to its grouped command before dispatch, so a
        # call that reaches this body skipped authorization's view of the real command: fail closed.
        raise RuntimeError("a public tool reached its handler without translation")

    def publish(name: str, title: str, description: str, schema: dict[str, Any], annotations, meta=None):
        function = replace_name(handler, name, description)
        tool = _published_tool_type().from_function(function, name=name, title=title, description=description,
                                                    annotations=annotations, meta=dict(meta) if meta else None,
                                                    output_schema=None)
        tool.parameters = schema
        tools[name] = tool

    for name, wire in surface.tools.items():
        if name in listed:
            publish(name, wire.title, wire.description, surface.schema(name),
                    ToolAnnotations(readOnlyHint=wire.effect == "read",
                                    destructiveHint=wire.destructive, idempotentHint=wire.idempotent or wire.effect == "read",
                                    openWorldHint=any(route.command in OPEN_WORLD_OPS | PUBLIC_SITE_READS for route in wire.routes)), wire.meta)
    for effect, door in DOORS.items():
        if door not in listed:
            continue
        operations = surface.door_operations(door, commands, listed=True)
        title, description = _DOOR_TEXT[effect]
        destructive = any(
            v.destructive for op in operations for r in surface._renderings[op.command] if r.name == op.rendering
            for v in r.variants if v.kind == op.kind)
        # A door is open-world when any operation it serves reaches a service outside the vault.
        open_world = any(operation_entries.reaches_outside(op.command, op.kind) for op in operations)
        publish(door, title, description, door_schema(door, operations),
                ToolAnnotations(readOnlyHint=effect == "read",
                                destructiveHint=destructive, idempotentHint=effect == "read", openWorldHint=open_world))
    return tools


def replace_name(handler, name: str, description: str):
    def call(**kwargs: object):
        return handler(**kwargs)

    call.__name__ = call.__qualname__ = name
    call.__doc__ = description
    call.__signature__ = inspect.Signature([inspect.Parameter(
        "arguments", inspect.Parameter.KEYWORD_ONLY, annotation=dict[str, Any])])  # type: ignore[attr-defined]
    call.__annotations__ = {"arguments": dict[str, Any]}
    return call


# --- Hooks ----------------------------------------------------------------------------------------


def write_selectors(tool_list: str = FULL_LIST) -> tuple[str, ...]:
    """Every `tool:operation` that lands a durable write, for a hook that cannot import this module.

    A typed write tool is stamped by its name alone; a door write by its operation. A call with
    `preview: true` lands nothing, and the hook reads that field itself.
    """
    surface = public_surface(tool_list)
    selectors = {name for name, tool in surface.tools.items() if tool.effect == "write" and tool.captures}
    for op in surface.doors[DOORS["write"]].values():
        operations = operation_entries.register_operations(op.command)
        if operations is not None and operations.capture_write and any(
            entry.kind == op.kind and entry.rendering == op.rendering and not entry.outward
            for entry in operations.entries
        ):
            selectors.add(f"{op.door}:{op.name}")
    if tool_list != FULL_LIST:
        # This list has a typed tool where the other one has a door write, so that tool counts as the write does.
        doored = (selector.partition(":") for selector in write_selectors())
        selectors |= {tool for door, _, name in doored if name and (tool := surface.tool_for(name, door))}
    return tuple(sorted(selectors))


def public_surface(tool_list: str | None = None) -> PublicSurface:
    """The surface of the named tool list, or of the list that the caller of this request gets."""
    return _surface(capabilities.current_tool_list() if tool_list is None else tool_list)


@functools.cache
def _surface(tool_list: str) -> PublicSurface:
    operations = {command: operation_entries.OPERATIONS.get(command) or operation_entries.register_operations(command)
                  for command in operation_entries.converted_commands()}
    carried = {command: ops for command, ops in operations.items() if ops is not None}
    if tool_list == FULL_LIST:
        return PublicSurface(carried)
    if tool_list != OPENAI_LIST:
        raise ValueError(f"unknown tool list: {tool_list!r}")
    from . import openai_tools

    return PublicSurface(carried, openai_tools.TOOLS, openai_tools.LEFT_OUT, openai_tools.HELP)


def typed_tool(name: str | None) -> WireTool | None:
    """The typed tool with this name: the one of the caller's list, else the one of the other list.

    A save that one list kept is found and read from either, so a name that the caller's list lacks is no unknown tool.
    """
    if name is None:
        return None
    return next((tool for surface in (public_surface(), *tool_lists()) if (tool := surface.tools.get(name)) is not None),
                None)


def tool_lists() -> tuple[PublicSurface, ...]:
    """The surface of every tool list that this server has: only Evermatter Cloud has the one for OpenAI's apps."""
    from . import cloud_cell

    return tuple(_surface(each) for each in ((FULL_LIST, OPENAI_LIST) if cloud_cell.cloud_mode_enabled() else (FULL_LIST,)))

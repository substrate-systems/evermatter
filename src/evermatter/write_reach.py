"""Tell a writer where a saved rule can reach, from the stance that recall serves."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from . import (
    activation_conventions,
    capabilities,
    context_catalogue,
    context_refs,
    context_views,
    lifecycle_statuses,
    note_types,
    positions,
    request_budget,
    semantic_language_registry,
    stance,
    standing_rules,
    working_set_runtime,
)
from .governance import connector_boundary, egress

log = logging.getLogger(__name__)

_SAY = {
    "every_turn": "The stance serves this line for you on every turn now. A later line can push it out.",
    "over_bound": "The stance reads this page, but its size limit left this line out.",
    "unknown": "The save completed. It is not yet known whether the stance serves this line.",
    "when_relevant": "The stance does not serve this line on every turn. Recall serves it when a turn reaches its page.",
}
_PREVIEW = (
    " If the person meant this line for every turn, preview it on the global profile with the supplied call. "
    "Acknowledge which topics and requests it covers. Say when global placement is still pending. "
    "Commit with the preview's review proof after the person confirms the exact line or explicitly requests that change."
)
# Only the title proposed for a new page: a profile page with no topics is the global profile, whatever its title.
_GLOBAL = "Global"


def after_write(root: Path, after: Any, before: Any = None) -> list[dict[str, Any]]:
    """Report each newly written standing or position unit. A failed stance read leaves the save intact."""
    previous = set() if before is None else {unit.fingerprint for unit in before.document.units}
    changed = [unit for unit in after.document.units if unit.unit_ref and unit.fingerprint not in previous]
    if not changed:
        return []
    try:
        registry = semantic_language_registry.load_for_page(root, after.path, after.frontmatter)
    except Exception:  # noqa: BLE001 - core traits still apply if a registry read fails after a save
        registry = semantic_language_registry.core_registry()
    units = [
        unit for unit in changed
        if registry.unit_has(unit, standing_rules.TRAIT) or registry.unit_has(unit, positions.TRAIT)
    ]
    if not units:
        return []
    try:
        with request_budget.optional_read("write.reach") as run:
            if run and (reach := _assess(root, after, units)) is not None:
                return reach
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a reach failure must never obscure a completed save
        log.debug("write reach unavailable", exc_info=True)
    return [_entry(unit.unit_ref, "unknown") for unit in units]


def _entry(ref: str, state: str, call: dict[str, Any] | None = None) -> dict[str, Any]:
    entry = {"state": state, "ref": ref, "say": _SAY[state]}
    if call is not None:
        entry.update(call=call, say=entry["say"] + _PREVIEW)
    return entry


def _assess(root: Path, after: Any, units: Sequence[Any]) -> list[dict[str, Any]] | None:
    if (
        not stance.enabled() or working_set_runtime.activation_packet_mode() != "maps"
        or activation_conventions.load_conventions(root).conventions.budget("stance_max_chars") == 0
    ):
        return None
    caller = context_views.CallerView.current(root)
    if not caller.sees(after.path):
        return None
    catalogue = context_catalogue.ContextCatalogue(root, read_only=True)
    try:
        if not catalogue.built():
            return None
        types = after.type_basis or note_types.Basis(root)
        on_stance = stance.takes_page(after, types)
        states = stance.write_states(
            root, caller, catalogue, today=date.today(), required_path=after.path if on_stance else None,
        )
        if states is None:
            return None
        profile_path = None
        if not on_stance:
            profiles = {
                entry.path for entry in catalogue.entries_by_id(catalogue.profile_ids())
                if entry.path and not entry.topics and entry.lifecycle_class is not None
                and lifecycle_statuses.Classification(entry.lifecycle_class).live
            }
            pending_profiles = catalogue.pending(profiles)
            profile_path = min((path for path in profiles if path not in pending_profiles and caller.sees(path)), default=None)
            if profiles and profile_path is None:
                return [_entry(unit.unit_ref, "when_relevant") for unit in units]
        profile_type = next(iter(types.keys(note_types.profile)), None) if not on_stance and profile_path is None else None
        may_offer = not on_stance and _may_write(root, profile_path, profile_type=profile_type, catalogue=catalogue)
        reach = []
        for unit in units:
            state, text = states.get(context_refs.stored(unit.unit_ref), ("when_relevant", unit.content))
            # A concurrent edit can keep the anchor while replacing the text this caller just saved.
            if text.strip() != unit.content.strip():
                state = "unknown"
            call = _call(unit, profile_path, profile_type) if may_offer and state == "when_relevant" else None
            reach.append(_entry(unit.unit_ref, state, call))
        return reach
    finally:
        catalogue.close()


def _may_write(
    root: Path, profile_path: str | None, *, profile_type: str | None = None,
    catalogue: context_catalogue.ContextCatalogue | None = None,
) -> bool:
    try:
        if profile_path is None:
            from .note import planned_destination

            if profile_type is None:
                return False
            path = planned_destination(root, note_type=profile_type, title=_GLOBAL)
            if catalogue is not None and catalogue.has_pending_below(Path(path).parent.as_posix()):
                # The catalogue may owe a newly created profile in this folder.
                return False
            connector_boundary.require_create(root, path)
        else:
            connector_boundary.require_target(root, profile_path)
            if egress.page_text_bounds(root, (profile_path,))[profile_path] is not None:
                return False
        return True
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a refused or unknown target cannot be suggested
        return False


def _call(unit: Any, profile_path: str | None, profile_type: str | None) -> dict[str, Any] | None:
    from .observe_memory import _authored_categories, _render_unit

    category = _authored_categories(unit) or unit.category
    args = {
        key: value for key, value in {
            "verdict": unit.verdict, "check_by": unit.check_by, "as_of": unit.as_of, "until": unit.until,
        }.items() if value is not None
    }
    if profile_path is None:
        line = _render_unit(
            kind=unit.kind, category=category, content=unit.content, tags=(), context=None,
            relations=(), anchor="rule", **args,
        )
        if unit.form == "compact":
            line = f"## Observations\n\n{line}"
        grouped, arguments = "remember", {
            "note_type": profile_type, "title": _GLOBAL, "content": line, "validate_only": True,
        }
    else:
        if unit.form != "compact":
            args["kind"] = unit.kind
        grouped, arguments = "observe_memory", {
            "path": profile_path, "operation": "validate", "category": category, "content": unit.content, **args,
        }
    try:
        call = capabilities.active_call_route(grouped, arguments)
    except ValueError:
        # A surface without the profile preview tool cannot follow its route.
        return None
    return call if call["tool"] in capabilities.active_tools(grouped) else None


def guard_reply(root: Path, result: Mapping[str, Any]) -> dict[str, Any]:
    """Release the written lines and preview routes that this caller may still see and use."""
    source_path = result.get("path") or result.get("new_path")
    answer = dict(result)
    reach = [entry for entry in answer.pop("reach") if isinstance(entry, Mapping) and isinstance(entry.get("ref"), str)
             and isinstance(entry.get("state"), str) and entry["state"] in _SAY]
    if not isinstance(source_path, str) or not source_path or not reach:
        return answer
    units = [
        {"ref": entry["ref"], "provenance": {"path": source_path, "anchor": source_path, "level": "unit"}}
        for entry in reach
    ]
    try:
        verdicts = egress.classify_units(root, units, whole_pages=True)
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - a reach failure never hides the save
        return answer
    entries = []
    targets = {}
    for entry, verdict in zip(reach, verdicts, strict=True):
        if verdict != egress.UNIT_KEPT:
            continue
        call = entry.get("call")
        if isinstance(call, Mapping) and isinstance(args := call.get("args"), Mapping):
            target = args.get("note", args.get("path"))
            profile_type = args.get("type", args.get("note_type"))
            content = args.get("text", args.get("content"))
            if (target is not None and not isinstance(target, str)) or (target is None and not isinstance(profile_type, str)):
                entries.append(_entry(entry["ref"], entry["state"]))
                continue
            key = (target, profile_type if target is None else None)
            if key not in targets:
                targets[key] = _may_write(root, target, profile_type=profile_type)
            if not targets[key] or not _released_line(root, source_path, entry["ref"], content):
                entry = _entry(entry["ref"], entry["state"])
        elif call is not None:
            entry = _entry(entry["ref"], entry["state"])
        entries.append(entry)
    if entries:
        answer["reach"] = entries
    return answer


def _released_line(root: Path, path: str | None, ref: str, text: str | None) -> bool:
    if not path or not isinstance(text, str) or not text:
        return False
    unit = {"ref": ref, "text": text, "provenance": {"path": path, "anchor": path, "level": "unit"}}
    try:
        return egress.classify_units(root, [unit], whole_pages=True) == [egress.UNIT_KEPT]
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - the save still lands if a preview cannot be released
        return False

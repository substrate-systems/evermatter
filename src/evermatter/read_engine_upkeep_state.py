"""The ``state.upkeep`` part of the read engine's frame: what the upkeep list reads of the worker's constants.

Each value comes from the constant or function that ``upkeep.review`` uses, so the two cannot drift apart. A reason is
its text, asked of ``upkeep._why`` with a mark at each place that a row fills. ``native/read-engine/src/review/upkeep/``
names what it does with each. The list also reads ``state.read``, and the frame grants the sidecar by its file name.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

#: A number that no reason holds, in place of a count that Python writes as a number.
_MANY = 987654321


def _worker() -> dict[str, Any]:
    """Whether this process hosts the worker, and how the worker stands there. Python words an absent list from it."""
    from . import dreamer

    live = dreamer.status()
    return {"hosted": dreamer.hosting(),
            **{name: live[name] for name in ("running", "waiting_reason", "waiting_since")}}


def _families() -> list[dict[str, Any]]:
    """The families in their order, how each one's stored row is served to the owner, and whether its clock counts."""
    from . import dreamer_families, upkeep

    release = {dreamer_families.ALIAS_FAMILY: "alias", dreamer_families.CONVENTION_FAMILY: "convention"}
    found = []
    for name in upkeep.FAMILY_ORDER:
        anew = dreamer_families.served_per_caller({"family": name}, withheld=False)
        # The engine computes a "python" family by a part of the state for that family alone, or leaves it to Python.
        found.append({"name": name, "clocked": not anew, "release": release.get(name, "python") if anew else "stored"})
    return found


def _why(kind: str, origins: Any = 0, reason: str = "", **measures: Any) -> str:
    from . import upkeep

    text = upkeep._why({"kind": kind, "measures": measures, "reason_code": reason}, origins)  # noqa: SLF001
    return text.replace(str(_MANY), "{count}")


def _kinds() -> dict[str, dict[str, Any]]:
    """What each kind is called, what its evidence must hold at least, and the reason that it gives."""
    from . import dreamer_families as families
    from . import upkeep

    one_and_many = (1, _MANY)
    new, stale = ([_why(families.CURATION_KIND, **{name: count}) for count in one_and_many]
                  for name in ("new_units", "stale_lines"))
    both = _why(families.CURATION_KIND, new_units=1, stale_lines=1)
    bounded = _why(families.CURATION_KIND, new_units=1, at_least=True)

    def named(reason: str) -> list[str]:
        return [_why(families.ALIAS_KIND, reason=reason, referrers=count, spelling="{spelling}") for count in one_and_many]

    def labelled(reason: str) -> str:
        return _why(families.CATEGORY_KIND, reason=reason, label="{label}", target="{target}")

    facts = {name: f"{{{name}}}" for name in (
        "row_ref", "label", "row_value", "field", "unit_ref", "unit_text", "relation")}
    valued = _why(families.DUPLICATE_KIND, **facts)
    part = _why(families.DUPLICATE_KIND, **facts, rows_complete=False, rows_compared=_MANY)
    learned, replaced = "learned_alias_referenced", "category_replaced"
    rules: dict[str, tuple[Any, Any]] = {
        families.LINK_KIND: ({"role": "target"}, {"method": {
            "texts": {method: _why(families.LINK_KIND, method=method) for method in upkeep._LINK_WHY},  # noqa: SLF001
            "otherwise": _why(families.LINK_KIND)}}),
        families.HYDRATION_KIND: (
            {"origins": families.HYDRATION_MIN_ORIGINS}, {"origins": _why(families.HYDRATION_KIND, "{count}")}),
        families.FOLD_KIND: ({"origins": families.FOLD_MIN_ORIGINS}, {"origins": _why(families.FOLD_KIND, "{count}")}),
        families.PROFILE_KIND: (
            {"origins": families.PROFILE_MIN_ORIGINS}, {"origins": _why(families.PROFILE_KIND, "{count}")}),
        families.CURATION_KIND: ("nothing", {"changes": {
            "new": new, "stale": stale, "joint": both.removeprefix(new[0]).removesuffix(stale[0]),
            "bounded": bounded.removesuffix(new[0])}}),
        families.ALIAS_KIND: ({"role": "referrer"}, {"names": {
            "code": learned, "coded": named(learned), "otherwise": named("")}}),
        families.TAG_KIND: ("others", {"spellings": _why(families.TAG_KIND, why="{why}")}),
        families.CATEGORY_KIND: ("nothing", {"labels": {
            "code": replaced, "coded": labelled(replaced), "otherwise": labelled("")}}),
        families.DUPLICATE_KIND: ("nothing", {"facts": {
            "valued": valued, "bounded": part.removeprefix(valued), "otherwise": _why(families.DUPLICATE_KIND)}}),
    }
    return {kind: {"label": upkeep.LABELS[kind], "needs": needs, "why": why, "accepts": kind == families.LINK_KIND}
            for kind, (needs, why) in rules.items()}


def _text(value: Any) -> str:
    """A part of the reply as the engine writes it: its keys stay in this order."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _calls() -> dict[str, Any]:
    """The calls of an item, spelled for the surface that asks. A link's own route stands where the tools are grouped."""
    from . import capabilities, upkeep

    accepts = None
    if capabilities.current_tool_shape() != "grouped":
        accepts = [_text(upkeep._accept_route({"args": args}, "{item}"))  # noqa: SLF001
                   for args in ({}, {"requested_relation": "{relation}"})]
    return {"dispose": _text(upkeep._dispose("{item}")), "accept": accepts}  # noqa: SLF001


def _names() -> dict[str, Any]:
    """What the names and the tags that pages share are judged by, and what makes a page one that an alias may name."""
    from . import (
        access,
        activation,
        dreamer_families,
        dreamer_store,
        find_corpus,
        kbdir,
        lifecycle_statuses,
        note_types,
        vault_skills,
    )
    from .vocabulary import registry

    pack = registry.load(lifecycle_statuses.SPEC, None).entries
    counted = dreamer_families._spelling_counts  # noqa: SLF001
    one, many = (counted({"{spelling}": count}).replace(str(_MANY), "{count}") for count in (1, _MANY))
    alike = [counted({spelling: 1}) for spelling in "ab"]
    return {
        "alias": dreamer_families.ALIAS_KIND,
        "tag": dreamer_families.TAG_KIND,
        "members": dreamer_store.MEMBER_BOUND,
        "others": dreamer_families._OTHER_MEMBERS,  # noqa: SLF001
        "evidence": dreamer_store.EVIDENCE_CAP,
        "sources": kbdir.managed_join("Sources/"),
        # The shipped registries alone: a page with a label of the vault's own stays with Python.
        "types": {key: note_types.governed_endpoint(kind) for key, kind in note_types.shipped_registry().types.items()},
        "statuses": {token: entry.attributes["class"] == "live" for token, entry in pack.items()},
        "append_only": sorted(area.casefold() for area in access.append_only_areas()),
        # A vault that left a managed folder also reads the tiers of a page that comes back to it.
        "moved": bool(kbdir.bound().former),
        "generated": sorted(find_corpus.NAVIGATION_BASENAMES),
        "broad_endings": list(activation.BREADTH_SLUG_SUFFIXES),
        "broad_tags": sorted(activation.BREADTH_TAGS),
        "skill_file": vault_skills.SKILL_FILE,
        "uses": [one, many],
        "joint": counted({"a": 1, "b": 1}).removeprefix(alike[0]).removesuffix(alike[1]),
    }


def _duplicates(root: Path) -> dict[str, Any]:
    """What makes a row and a page that it cites a proposal of the duplicate family."""
    from . import dreamer_families, duplicate_facts, read_engine_unit_state, semantic_contract

    corpus, _ = semantic_contract.borrow_link_snapshot(root)
    return {
        "family": dreamer_families.DUPLICATE_FAMILY,
        "kind": dreamer_families.DUPLICATE_KIND,
        "rows": duplicate_facts.ROWS_PER_PAGE,
        "least": duplicate_facts.MIN_VALUE_CHARS,
        "quote": duplicate_facts.QUOTE_CHARS,
        "relation": duplicate_facts.proposed_relation(),
        # Without a published corpus `page_citations` resolves no page, and Python leaves each row of the family out.
        "published": corpus is not None,
        "units": read_engine_unit_state.state(root),
    }


def upkeep_frame_state(vault_root: Path) -> dict[str, Any]:
    """The frame's ``state.upkeep``, for the surface that this call is bound to."""
    from . import attention, dreamer, dreamer_families, dreamer_store, review_state, upkeep

    return {
        "setting": dreamer.setting(),
        "worker": _worker(),
        "sidecar": {"file": dreamer_store.SIDECAR_NAME, "schema": str(dreamer_store.SCHEMA_VERSION)},
        "decided": {
            "file": str(review_state.state_path(Path(vault_root))),
            "version": review_state.SCHEMA_VERSION,
            "most_bytes": review_state._STATE_READ_LIMIT,  # noqa: SLF001
            "today": dt.date.today().isoformat(),
            "defaults": dict(review_state.DEFAULT_DISPOSITIONS),
        },
        "bounds": {"default": upkeep.DEFAULT_REVIEW_LIMIT, "most": upkeep.MAX_REVIEW_LIMIT,
                   "shown": upkeep.SHOWN_EVIDENCE},
        "states": sorted(upkeep._REVIEW_STATES),  # noqa: SLF001
        "families": _families(),
        "kinds": _kinds(),
        "prefix": upkeep.UPKEEP_PREFIX,
        "held": attention.HOLD_REVIEW_NAMESPACE,
        "calls": _calls(),
        "permission": dreamer_families.PERMISSION,
        "names": _names(),
        "duplicates": _duplicates(Path(vault_root)),
    }

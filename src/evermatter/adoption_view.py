"""An adoption run as one caller may see it.

Every caller of a stage shares its runs, so a run that an owner scanned names files that a restricted caller may not
see. That caller reads the run without them (`without`): what the run would say if the files had never been staged.
Before that caller moves a page on, the hidden files that the page has not filed leave it (`left_to_others`), so no
failure of theirs is recorded and a later scan by a caller who sees them files them.

These functions read and copy the run object alone. `adoption_run` decides who is restricted and what a view hides.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Set
from pathlib import Path

from . import adoption_plan, export_sidecars, kept_speech


def _rule_path(entry: object) -> object:
    return entry.get("path") if isinstance(entry, dict) else entry


def paths_of(run: dict) -> set[str]:
    """Every vault-relative path that the run's record names as a file or folder of its scan."""
    selection = run.get("selection") or {}
    rules = selection.get("rules") or {}
    named: list[object] = [row.get("path") for row in run.get("inventory") or ()]
    named += selection.get("paths") or ()
    named += (_rule_path(entry) for key in ("include", "exclude", "overrides") for entry in rules.get(key) or ())
    named += run.get("outcomes") or ()
    for part in (run.get("plan") or {}, run.get("plan_draft") or {}):
        named += (item["original_path"] for item in part.get("items") or ())
        named += (row.get("path") for row in part.get("skipped") or ())
    return {path for path in named if isinstance(path, str)}


def without(root: Path, run: dict, gone: Set[str], uncaptioned: Set[str] = frozenset()) -> dict:
    """The run as its record would read without the files `gone`, and without the sidecar facts of the photos `uncaptioned`.

    The run itself is returned when nothing of it changes, and it is never changed in place. A figure that the record
    keeps no parts of (the transcript pages that a plan counted) is left out when a file of it is gone.
    """
    if not gone and not uncaptioned:
        return run
    seen = dict(run)
    inventory = run.get("inventory") or []
    lost = [row for row in inventory if row.get("path") in gone]
    if lost:
        seen["inventory"] = [row for row in inventory if row.get("path") not in gone]
    selection = run.get("selection")
    if selection:
        seen["selection"] = _selection_without(root, selection, gone, lost)
    for part in ("plan", "plan_draft"):
        if run.get(part):
            seen[part] = _plan_without(run[part], gone, uncaptioned)
    if draft := seen.get("plan_draft"):
        read = ((selection or {}).get("paths") or [])[: draft["next"]]
        draft["next"] -= sum(path in gone for path in read)
    if run.get("outcomes"):
        seen["outcomes"] = {path: outcome for path, outcome in run["outcomes"].items() if path not in gone}
    if run.get("scope") is not None:
        seen["scope"] = [path for path in run["scope"] if path not in gone]
    if gone:
        seen.pop("apply_stop", None)  # its figures and its text count the files of a chunk
    return seen


def _selection_without(root: Path, selection: dict, gone: Set[str], lost: list[dict]) -> dict:
    rules = selection.get("rules") or {}
    chosen = set(selection.get("paths") or ())
    excluded = [rule for rule in rules.get("exclude") or () if isinstance(rule, str)]
    rejected = Counter(selection.get("rejected_counts") or {})
    waiting = selection.get("waiting_for_sidecars") or 0
    known = export_sidecars.photo_formats(root) if waiting else ()
    for row in lost:
        path = row["path"]
        if row.get("kind") == "folder" or path in chosen or any(path == rule or path.startswith(f"{rule}/") for rule in excluded):
            continue
        if not row.get("eligible") or row.get("junk"):
            rejected["JUNK" if row.get("eligible") else row.get("reason") or "UNSUPPORTED_IMPORT_TYPE"] -= 1
        elif waiting and export_sidecars.may_wait(path, row.get("bytes") or 0, known):
            waiting -= 1
    seen = {
        **selection,
        "paths": [path for path in selection.get("paths") or () if path not in gone],
        "classification": {path: kind for path, kind in (selection.get("classification") or {}).items() if path not in gone},
        "rules": {
            key: [entry for entry in value if _rule_path(entry) not in gone] if isinstance(value, list) else value
            for key, value in rules.items()
        },
        "rejected_counts": {code: count for code, count in rejected.items() if count > 0},
    }
    if "waiting_for_sidecars" in selection:
        seen["waiting_for_sidecars"] = waiting
    return seen


def _targets(items: Iterable[dict]) -> set[str]:
    """The pages that these planned items make or found."""
    return {
        target for item in items
        for target in (item.get("target_path"), (item.get("note") or {}).get("target_path"), item.get("existing_note")) if target
    }


def _plan_without(plan: dict, gone: Set[str], uncaptioned: Set[str]) -> dict:
    items = [item for item in plan.get("items") or () if item["original_path"] not in gone]
    dropped = [item for item in plan.get("items") or () if item["original_path"] in gone]
    lost_targets = _targets(dropped) - _targets(items) if dropped else set()
    items = [_item_without(item, gone, lost_targets, uncaptioned) for item in items]
    seen = {**plan, "items": items, "skipped": [row for row in plan.get("skipped") or () if row.get("path") not in gone]}
    if "total_bytes" in plan:
        seen["total_bytes"] = adoption_plan.plan_total_bytes(items)
    if "notes" in plan:
        seen["notes"] = adoption_plan.note_counts(items)
    if any(kept_speech.candidate(path) is not None for path in gone):
        seen.pop("kept_speech", None)
    return seen


def _item_without(item: dict, gone: Set[str], lost_targets: Set[str], uncaptioned: Set[str]) -> dict:
    """A planned item that names nothing of `gone`: a link to a page of theirs reads as one that found no page."""
    seen = item
    if "sidecar" in item and item["original_path"] in uncaptioned:
        seen = {key: value for key, value in seen.items() if key != "sidecar"}
    if item.get("duplicate_of") in gone:
        seen = {key: value for key, value in seen.items() if key not in ("duplicate_of", "mapping")}
        seen["action"] = "copy-as-source"
    if (item.get("kept") or {}).get("recording") in gone:
        seen = {**seen, "kept": {**item["kept"], "recording": None}}
    return adoption_plan.without_links_to(seen, lost_targets) if lost_targets else seen


def left_to_others(run: dict, hidden: Callable[[str], bool], uncaptioned: Set[str], settled: Callable[[str], bool]) -> set[str]:
    """The files that leave a page before a caller who may not see all of it moves it on.

    They are the hidden files that are not `settled` (filed, or held by an interrupted call), the photos that the page
    planned with a caption this caller may not see (`uncaptioned`), and each item that the plan settles on one of them:
    a repeat of its bytes, or a transcript of its recording or with a further part of its own that is hidden.
    """
    items = [item for part in (run.get("plan") or {}, run.get("plan_draft") or {}) for item in part.get("items") or ()]
    gone = {path for path in paths_of(run) if not settled(path) and hidden(path)}
    gone |= {
        item["original_path"] for item in items
        if "sidecar" in item and item["original_path"] in uncaptioned
        or any(hidden(member) for member in (item.get("kept") or {}).get("members") or ())
    }
    while True:
        more = {
            item["original_path"] for item in items
            if item.get("duplicate_of") in gone or (item.get("kept") or {}).get("recording") in gone
        } | gone
        more = {path for path in more if not settled(path)}
        if more == gone:
            return gone
        gone = more

"""Cut the words out of the recap journals and chain their lines anew.

The owner replays the new journal under all its rules before it is written, so a journal either stays valid or stays
as it was. One that carries the plan of a clean-up run is not cleaned: the run's approval comes from its exact text.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import curation, episode_model, episode_store, privacy_log
from .progress import Progress
from .report import Outcome
from .rewriting import Paths, without_words
from .wordings import REMOVED, Wordings

PLACE = "recap journals"
KEPT_KEY = "pages find this recap journal by its key, which holds the words, so the key stays"
KEPT_RULES = "without the words the steps in this recap journal would no longer follow from each other, so it stays"


def clean(root: Path, wordings: Wordings, progress: Progress) -> list[Outcome]:
    """Take the words out of every journal. What stays is named at the end, with ``kept_because``.

    ``progress`` is that of the removal, whose pages have their new paths.
    """
    with privacy_log.withholding(wordings.holds):
        paths = Paths(root, wordings, progress)

        def cut(text: str) -> str:
            now = paths.value(text)
            return without_words(text, wordings) if now == REMOVED else now

        def whole(text: str) -> str:
            return paths.value(text)

        for store, identity, journal in episode_store.stored(root):
            if carries_plan(journal) or not wordings.holds(journal):
                continue
            # A replaced text can be longer than the words were, and then exceed a limit that the whole one keeps.
            for change in (cut, whole):
                try:
                    store.rewrite(identity, lambda prior, change=change: _changed(prior, identity, change))  # noqa: B023
                    break
                except (episode_model.EpisodeError, curation.CurationError) as error:
                    if error.code != "EPISODE_JOURNAL_INVALID":
                        raise
    return [Outcome(PLACE, "done")]


def carries_plan(value: Any) -> bool:
    if isinstance(value, dict):
        return "plan_id" in value or any(map(carries_plan, value.values()))
    return isinstance(value, list) and any(map(carries_plan, value))


def kept_because(root: Path, path: Path, wordings: Wordings) -> str | None:
    """Why the journal at ``path`` still holds the words; None for a file that is no valid journal."""
    found = episode_store.at_path(root, path)
    if found is None:
        return None
    return KEPT_KEY if wordings.holds(found[2]["episode_key"]) else KEPT_RULES


def _changed(journal: dict[str, Any], identity: str, text: Callable[[str], str]) -> dict[str, Any]:
    """The journal with every text passed through ``text``. Ids that come from a changed key follow it."""
    ids: dict[str, str] = {}

    def new(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: new(item) for key, item in value.items()}
        if isinstance(value, list):
            return [new(item) for item in value]
        return ids.get(value) or text(value) if isinstance(value, str) else value

    transitions = []
    for event in journal["transitions"]:
        before, args = event["args"], new(event["args"])
        if event["action"] == "declare_candidate":
            ids[episode_model.candidate_id(identity, before["key"])] = episode_model.candidate_id(identity, args["key"])
        elif event["action"] == "revise_proposal":
            args["proposal"]["alternatives"].sort(key=episode_model._json)  # noqa: SLF001 - the model's own order
            for leaf, changed in zip(before["proposal"]["leaves"], args["proposal"]["leaves"], strict=True):
                ids[episode_model.leaf_id(before["candidate"], leaf["leaf_key"])] = episode_model.leaf_id(
                    args["candidate"], changed["leaf_key"])
        transitions.append({**event, "args": args})
    return {**journal, "input_evidence": new(journal["input_evidence"]), "transitions": transitions}

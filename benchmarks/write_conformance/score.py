"""Moves the reference twin and the candidate's twin through the same steps and keeps what each step showed."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from read_conformance.fixtures import NESTED, ROOT

from evermatter.reply_judge import Diff
from evermatter.stored_rows import Address, Field, Rows

from . import compare
from .candidate import At
from .cases import BY_ID, SAVED
from .declared import entries
from .histories import History
from .image import LINE

#: The reason of a step that asks the core for nothing.
READS = "no save that it is asked for"
#: Why the engine leaves a save to Python because of the call, the page that it names or the state of the vault. Any other
#: reason is a fault of the run (its engine, lease, gate or time), which then says nothing about a save that it could make.
_ABOUT_THE_SAVE = frozenset({
    "answered", "approval", "args_unported", "case_twin", "citations", "class_scope", "collection_shape",
    "dependents", "derivation_behind", "edge_check", "excluded_pages", "folders_unsafe", "governance",
    "graph_behind", "index_building", "index_value", "lineage_owed", "log_rotation", "move_pending", "name_rule", "name_unresolved",
    "not_owner", "page_unported", "path_failed", "path_held", "policy_change", "projected_links", "registry_skew",
    "replaced", "reserved_tree", "shape_history", "side_file", "sources_removed", "statement_removed", "surface",
    "vault_layout",
})
#: The one save that the engine may not end in its time on a slow machine: it moves more than a thousand entries of the log
#: to an archive page. Python then makes it, as it does for a person. Only the step is named, so any other late save is a fault.
_MAY_BE_LATE = frozenset({At("create_note/full_log", 8)})

OPENING = At("opening", 0)
MATCHED, DIFFERENT, UNCOMPARED = "matched", "different", "uncompared"


@dataclass
class Scored:
    """One step: what Python did, and every way in which the candidate did something else."""

    at: At
    command: str
    says: str
    layout: str
    diffs: list[Diff] = field(default_factory=list)
    carried: int = 0
    #: Why Python made this step in the candidate's twin too, or None when the candidate did.
    python_made: str | None = None
    #: The step saved, and the store had left Python's title index behind. Python never saves so; the engine does.
    titles_waited: bool = False
    #: The advice that Python found for this step and the engine's reply says it left out.
    advice_left_out: list[str] = field(default_factory=list)
    #: The tool that the step calls. A case of one command also calls others.
    tool: str = ""

    @property
    def name(self) -> str:
        return f"{self.at.case}#{self.at.step}" + (f" {self.layout}" if self.layout == NESTED else "")

    @property
    def verdict(self) -> str:
        """A difference counts whoever made the step, but Python cannot match itself."""
        return DIFFERENT if self.diffs else UNCOMPARED if self.python_made else MATCHED

    @property
    def classes(self) -> list[str]:
        return list(dict.fromkeys(diff.cls for diff in self.diffs))


@dataclass
class Run:
    """One fixture's two twins, compared."""

    fixture: str
    layout: str
    steps: list[Scored] = field(default_factory=list)
    declared: Counter[Field] = field(default_factory=Counter)
    minted: dict[str, set[str]] = field(default_factory=dict)
    # What makes the run itself worthless: a case that tests nothing, or a store that fails its own check.
    broken: list[str] = field(default_factory=list)
    #: Who made the candidate's commits, where the candidate counts them.
    commits: Counter[str] = field(default_factory=Counter)
    #: What the daily audit says of the saves that the engine made, where the engine made them itself.
    audit: dict[str, Any] | None = None
    #: The step of each save that the audit names.
    audited: list[At] = field(default_factory=list)
    title_waits: list[At] = field(default_factory=list)


def score(
    fixture: str, reference: dict[str, Any], candidate: dict[str, Any], name: str = "python", layout: str = ROOT,
) -> Run:
    """Compare the two recorded twins. ``name`` says which candidate the second one is."""
    reference, candidate = compare.filled(reference, candidate)
    python, other = (compare.Twin(twin["columns"], {}, append_only=twin["append_only"], declared=entries(name))
                     for twin in (reference, candidate))
    run = Run(fixture, layout, commits=Counter(candidate["commits"]), audit=candidate["audit"])
    run.audited = _named(candidate)
    run.broken += [f"no call: {line}" for line in reference["unasked"]]
    ended = [f"the {role} twin ended at {twin['ended']}" for role, twin in (("reference", reference), ("candidate", candidate))
             if twin.get("ended")]
    run.broken += ended
    short = bool(ended) or len(reference["steps"]) != len(candidate["steps"])
    ours_at, theirs_at = ([step["at"] for step in twin["steps"]] for twin in (reference, candidate))
    both = set(ours_at) & set(theirs_at)
    if ended or candidate.get("real"):  # what both twins did is still compared
        ours_at, theirs_at = ([at for at in each if at in both] for each in (ours_at, theirs_at))
    if ours_at != theirs_at:
        run.broken.append(f"{fixture}: the twins did not run the same steps")
        return run
    run.broken += [f"the capture of changed keys missed in the {role} twin: {name}"
                   for role, twin in (("reference", reference), ("candidate", candidate)) for name in twin["missed"]]
    opening = compare.opened(python, other, *_openings(reference, candidate))
    run.steps.append(Scored(OPENING, "opening", "", layout, opening.diffs))
    run.declared += opening.declared
    store_moved = False
    for ours, theirs in zip(_shared(python, reference, both), _shared(other, candidate, both), strict=True):
        at = At(*ours["at"])
        python.declared = other.declared = entries(name, python_made=theirs["python_made"] not in (None, READS))
        verdict = compare.judge(python, other, ours, theirs)
        # Python is held to its own proof too: a rule that it fails would accuse a core of what Python does.
        run.broken += [f"{at.case}#{at.step}: python itself: {diff.example}"
                       for diff in compare.unproved(python, ours["reply"], claims=ours["claims"])]
        if ours["says"] != ours["expect"]:
            run.broken.append(f"{at.case}#{at.step}: expected {ours['expect']!r}, python answered {ours['says']!r}{_why(ours['reply'])}")
        command = at.case.partition("/")[0]
        is_known_late = theirs["python_made"] == "deadline" and at in _MAY_BE_LATE
        if (reason := theirs["python_made"]) not in (None, READS, *_ABOUT_THE_SAVE) and not is_known_late:
            run.broken.append(f"{at.case}#{at.step}: the engine made no save, for a reason of the run and not of the save: {reason}")
        # A commit leaves the index behind until its next reader, and that can be a reader in the background, such as the due
        # list. So which twin's index is behind after a commit says when each reader came. An index that a twin holds and
        # calls current is compared title by title. After a step without a commit, a twin that is behind has lost its index.
        behind, moved = ours["titles_behind"], store_moved
        store_moved = ours.get("titles_withdrawn", False) or any(address.sink == "store" for twin in (ours, theirs) for address in twin["changed"])
        maps = (ours.get("titles"), theirs.get("titles"))
        if None not in maps and maps[0] != maps[1]:
            apart = sorted(title for title in maps[0].keys() | maps[1].keys() if maps[0].get(title) != maps[1].get(title))
            verdict.diffs.append(Diff("title_index:targets", f"{len(apart)} titles name different pages in the twins, first " + "; ".join(
                f"{title!r}: python {maps[0].get(title)} / candidate {maps[1].get(title)}" for title in apart[:3])))
        elif behind != theirs["titles_behind"] and (moved or None not in maps):
            run.title_waits.append(at)
        elif behind != theirs["titles_behind"]:
            verdict.diffs.append(Diff("title_index:behind", f"before the step: python {behind} / "
                                                            f"candidate {theirs['titles_behind']}"))
        run.steps.append(Scored(at, command, ours["says"], layout, verdict.diffs, verdict.carried, theirs["python_made"],
                                ours["titles_behind"] and ours["says"] == SAVED,
                                [] if theirs["python_made"] else ours["advice_left_out"], theirs.get("routed") or ours["tool"]))
        run.declared += verdict.declared
        run.minted.setdefault(ours["tool"], set()).update(ours["minted"])
    for name, twin in (("python", reference), ("candidate", candidate)):
        if twin["proofs"]["integrity"] not in (["ok"], None):
            run.broken.append(f"{fixture}: SQLite's integrity check of the {name} store: {twin['proofs']['integrity'][:3]}")
    # A twin that ended early has a longer chain or a shorter one, which says nothing of the steps that both did.
    if not short and reference["proofs"]["chain"] != candidate["proofs"]["chain"]:
        run.steps[-1].diffs.append(Diff("chain:value", f"python {reference['proofs']['chain']} / "
                                                       f"candidate {candidate['proofs']['chain']}"))
    return run


def _openings(reference: dict[str, Any], candidate: dict[str, Any]) -> tuple[Rows, Rows]:
    """The state that each twin starts from.

    A twin that reads only what each step changes knows the opening of the rows that it changed. A row that the other twin
    alone changed was there in this one too, for both are copies of one vault, so it starts as the other twin recorded
    it and is different from the step that changed it on one side. A row that this twin changed and that is not in its
    opening was not there, and nothing fills that in. A twin that reads whole images lacks no row.
    """
    ours, theirs = reference["opening"], candidate["opening"]
    if not all(twin.get("captured", twin.get("real")) for twin in (reference, candidate)):
        return ours, theirs
    mine, yours = ({address for step in twin["steps"] for address in step["changed"]} for twin in (reference, candidate))
    return ({**ours, **{address: row for address, row in theirs.items() if address not in ours and address not in mine}},
            {**theirs, **{address: row for address, row in ours.items() if address not in theirs and address not in yours}})


def _shared(twin: compare.Twin, recorded: dict[str, Any], both: set[tuple[str, int]]) -> Iterator[dict[str, Any]]:
    """The steps that ``both`` twins did. What this one stored in another step is where its later ones start from."""
    known: dict[str, int] = {}
    for step in recorded["steps"]:
        changed = _lines_by_step(step, known)
        if step["at"] in both:
            yield {**step, "changed": changed}
        else:
            twin.advance(changed)


def _lines_by_step(step: dict[str, Any], known: dict[str, int]) -> dict[Address, Any]:
    """What the step changed, with each new line of a log numbered within its step.

    A call that one twin repeated leaves one line more in its log. By their place in the file, every later line of that twin
    would then be compared with the line of another save. ``known`` holds how many lines each file has.
    """
    changed, news = {}, Counter()
    for address, row in sorted(step["changed"].items(), key=lambda pair: pair[0].key if pair[0].table == LINE else ()):
        if address.table == LINE and address.sink.startswith("log:"):
            (number,) = address.key
            if number >= known.setdefault(address.sink, number):
                known[address.sink] = number + 1
                address = address._replace(key=(f"{step['at'][0]}#{step['at'][1]}+{news[address.sink]}",))
                news[address.sink] += 1
        changed[address] = row
    return changed


def _named(twin: dict[str, Any]) -> list[At]:
    """The steps of the saves that the audit gives as examples: each stored its own token."""
    tokens = [example["token"] for example in (twin["audit"] or {}).get("examples", ())]
    return [At(*step["at"]) for step in twin["steps"]
            if tokens and any(token in str(row) for row in step["changed"].values() if row for token in tokens)]


def _why(reply: Any) -> str:
    """What a refusal says, so that a case with a wrong expectation can be put right without another run."""
    refusal = reply.get("error") if isinstance(reply, dict) else None
    return f": {str(refusal.get('message'))[:300]}" if isinstance(refusal, dict) else ""


def silence(case: str, layout: str) -> str:
    """Why ``case`` compares none of the engine's saves in ``layout``, as the case list says it."""
    return BY_ID[case].python if case in BY_ID and layout in BY_ID[case].python_in else ""


def unheard(runs: list[Run]) -> dict[str, bool]:
    """The cases of these runs, and whether Python made each of their steps, so that nothing of the engine's was compared."""
    found: dict[str, bool] = {}
    for step in (step for run in runs for step in run.steps if step.at != OPENING):
        found[step.at.case] = found.get(step.at.case, True) and step.python_made is not None
    return found


def kept(runs: list[Run]) -> list[str]:
    """The cases of these runs in which the candidate made every save itself."""
    found: dict[str, bool] = {}
    for step in (step for run in runs for step in run.steps if step.at != OPENING and step.python_made != READS):
        found[step.at.case] = found.get(step.at.case, True) and step.python_made is None
    return [case for case, own in found.items() if own]


def misdeclared(runs: list[Run]) -> list[str]:
    """The cases that compare none of the engine's saves in these runs of one layout and do not say why, and the reverse.

    Python makes such a save in both twins, so the case finds no difference whatever the engine does.
    """
    return [f"{case}: " + ("a save of the engine is compared, so its `python` is out of date" if silence(case, runs[0].layout) else
                           "Python made every save of it, so it compares nothing, and it does not say why (`Case.python`)")
            for case, silent in unheard(runs).items() if silent != bool(silence(case, runs[0].layout))]


def idle(runs: list[Run]) -> list[str]:
    """The commands whose own cases asked the engine for a save in these runs of one layout, and that it never made."""
    asked = [step for run in runs for step in run.steps if step.tool == step.command and step.python_made != READS]
    made = {step.tool for step in asked if step.python_made is None}
    return [f"{tool}: the engine made none of these saves, so the run proves nothing about them"
            for tool in dict.fromkeys(step.tool for step in asked) if tool not in made]


def compared(history: History, run: Run) -> int:
    """How many of the history's comparisons were made: both twins reached the end of that window."""
    reached = max((step.at.step for step in run.steps if step.at != OPENING), default=-1)
    return sum(last <= reached for last in history.checks)


def by_core(history: History, run: Run, commands: Sequence[str]) -> tuple[Counter[str], Counter[str]]:
    """The saves that ported commands asked for, by command, and those of them that the core made."""
    judged = {step.at.step: step for step in run.steps if step.at != OPENING}
    asked = [save for save in history.saves if save.step in judged and save.command in commands]
    return Counter(save.command for save in asked), Counter(save.command for save in asked if judged[save.step].python_made is None)


#: The reason that the engine gives back a save with while the rows of an earlier one are not derived yet.
BEHIND = "derivation_behind"


def thin(history: History, run: Run, commands: Sequence[str]) -> list[str]:
    """Why this run of a history says little about the core, though nothing in it may differ: Python makes in both twins what
    the core hands back. ``commands`` are those that the core saves, or none where the candidate is no core."""
    found = []
    if (made := compared(history, run)) < len(history.checks):
        found.append(f"the run ended before its last comparison: {made} of {len(history.checks)} were made")
    if not commands:
        return found
    asked, core = by_core(history, run, commands)
    if 2 * core.total() < asked.total():
        found.append(f"the core made {core.total()} of the {asked.total()} saves that ported commands asked for, less than half")
    judged = {step.at.step: step for step in run.steps if step.at != OPENING}
    # A store that is still behind gives back every save, so that reason says nothing about the command.
    late = {save.command for save in history.saves if save.step in judged and judged[save.step].python_made == BEHIND}
    found += [f"{command}: the core made none of its {asked[command]} saves" for command in commands
              if not core[command] and command not in late]
    if not any(save.other and save.step in judged and judged[save.step].python_made is None for save in history.saves):
        found.append("no second writer came between a plan and a commit that the core then made")
    return found

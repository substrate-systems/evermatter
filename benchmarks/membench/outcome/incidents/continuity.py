"""Continuity cases: what one conversation wrote and a later one must find, planted as a case's own steps.

A continuity case carries one ``continuity`` object beside the keys any single-session case has. The case's
``prompt`` (or ``turns``) is the later conversation; the object is the earlier one's writes and how to read them:

``prior``       steps planted before the later conversation starts, through the arm's own writers
                (``continuity_arm.py``). A step is ``{id, op, ...}`` with ``op`` one of ``note``, ``source``,
                ``episode``, ``supersede`` or ``collection`` (a Records collection with its rows), and ``age_hours``,
                how many hours before the turn the page's file was last touched: its place in the vault's recency
                order, apart from the day its text states.
``late``        ``{after_turn, steps}``: steps planted after that turn of a running session, as another client's
                write that lands while the session is open. A Claude Code actor only.
``distractors`` ``{count, seed}``: pages generated at run time from the seed (``distractors.py``) and planted with
                the prior steps, so the case's pages sit among a working vault's coding-session recaps and
                screenshots. Nothing generated is committed; the planted result is kept as files in the runner's
                cache and laid into each unit (``distractor_template.py``).
``gold``        the pages the key needs, each ``{name, step}`` (a step's page) or ``{name, row: {collection,
                where}}`` (a planted Records row, found by the exact field values the case planted). Either may add
                ``judged_by``, the judge's field for whether the answer used that page.

Dates a step's text states are written ``{day}``, ``{day-1}`` to ``{day-7}``: the run's UTC date, and the days before.
A case states offsets from its turn, never an absolute date, so it reads the same on every day it runs (the product
and the actor read the wall clock; no harness can freeze it).

``attribute`` reads each gold page's stages after the session (``stage_attribution.py``).
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path

from ..isolation import fresh_vault
from . import distractor_template, distractors, stage_attribution

ARM = Path(__file__).with_name("continuity_arm.py")
OPS = ("note", "source", "episode", "supersede", "collection")
KEYS = frozenset({"prior", "late", "distractors", "gold"})
#: What each op needs of a step. Closed: it is the arm's own writers' signatures, not a vocabulary of the data.
REQUIRED = {
    "note": ("title", "note_type", "content"),
    "source": ("title", "source_kind"),
    "episode": ("subject",),
    "supersede": ("replaces", "title", "note_type", "content", "reason"),
    "collection": ("manifest_path", "manifest"),
}
#: Pages planted per arm-side process. ``run_arm_side`` bounds a process at 300 s; a chunk of 20 leaves room for a slow
#: writer on a busy machine.
CHUNK = 20
MAX_DAYS_BACK = 7
ArmSide = Callable[..., dict]


def _steps_problem(steps: object, taken: set[str], *, late: bool = False) -> str | None:
    if not isinstance(steps, list) or not steps:
        return "steps are a non-empty list"
    for step in steps:
        if not isinstance(step, dict) or step.get("op") not in OPS:
            return f"each step is an object whose `op` is one of {OPS}"
        if (
            not isinstance(step.get("id"), str)
            or not step["id"]
            or step["id"] in taken
            or step["id"].startswith(distractors.ID_PREFIX)
        ):
            return f"each step has a unique non-empty string `id` that does not start with {distractors.ID_PREFIX!r}"
        missing = [key for key in REQUIRED[step["op"]] if not step.get(key)]
        if missing:
            return f"step {step['id']!r} ({step['op']}) needs {missing}"
        if step["op"] == "source" and not (step.get("file") or step.get("content")):
            return f"source step {step['id']!r} needs a `file` of the case's library or authored `content`"
        if step["op"] == "supersede" and step["replaces"] not in taken:
            return f"supersede step {step['id']!r} replaces {step['replaces']!r}, which no earlier step planted"
        if "domain" in step and (
            step["op"] not in ("note", "source") or not isinstance(step["domain"], str)
        ):
            return f"step {step['id']!r}: `domain` is a domain key on a note or source step (an episode has none)"
        if "age_hours" in step and late:
            # The writers index a late page while the session runs; backdating it then parks it in the catalogue's
            # pending table, a miss the harness made and the product never would.
            return f"step {step['id']!r}: a late step is written now and takes no `age_hours`"
        if "age_hours" in step and (
            not isinstance(step["age_hours"], (int, float)) or step["age_hours"] < 0
        ):
            return f"step {step['id']!r}: `age_hours` is a non-negative number"
        taken.add(step["id"])
    return None


def validate(case: dict) -> None:
    """Refuse a continuity object that could pass or fail on nothing, before any session starts."""
    spec = case["continuity"]
    name = case["id"]
    if not isinstance(spec, dict) or set(spec) - KEYS or not spec.get("gold"):
        raise SystemExit(
            f"case {name}: `continuity` is an object of {sorted(KEYS)} with a non-empty `gold`"
        )
    if case.get("transport") != "http":
        raise SystemExit(
            f"case {name}: a continuity case runs on the loopback server: `transport` is `http`"
        )
    taken: set[str] = set()
    late_spec = spec.get("late")
    late_steps = late_spec.get("steps") if isinstance(late_spec, dict) else None
    steps = [
        *(spec.get("prior") if isinstance(spec.get("prior"), list) else ()),
        *(late_steps if isinstance(late_steps, list) else ()),
    ]
    absent = sorted(
        {step["file"] for step in steps if isinstance(step, dict) and step.get("file")}
        - set(case.get("files", {}))
    )
    if absent:
        raise SystemExit(
            f"case {name}: continuity steps name files {absent} that the case's `files` does not list"
        )
    if "prior" in spec and (problem := _steps_problem(spec["prior"], taken)):
        raise SystemExit(f"case {name}: continuity.prior: {problem}")
    if "late" in spec:
        late = spec["late"]
        turns = case.get("turns") or []
        if (
            not isinstance(late, dict)
            or set(late) != {"after_turn", "steps"}
            or type(late["after_turn"]) is not int
            or not 1 <= late["after_turn"] < len(turns)
        ):
            raise SystemExit(
                f"case {name}: continuity.late is {{after_turn, steps}}, after a turn that another turn follows"
            )
        if case.get("client", "claude") != "claude":
            raise SystemExit(
                f"case {name}: continuity.late is played by the Claude Code actor only"
            )
        if problem := _steps_problem(late["steps"], taken, late=True):
            raise SystemExit(f"case {name}: continuity.late: {problem}")
    if "distractors" in spec:
        spread = spec["distractors"]
        if (
            not isinstance(spread, dict)
            or set(spread) != {"count", "seed"}
            or any(type(spread[key]) is not int or spread[key] < 0 for key in spread)
        ):
            raise SystemExit(
                f"case {name}: continuity.distractors is {{count, seed}}, whole numbers"
            )
    names = [entry.get("name") if isinstance(entry, dict) else None for entry in spec["gold"]]
    if len(set(names)) != len(names) or not all(
        isinstance(entry, str) and entry for entry in names
    ):
        raise SystemExit(f"case {name}: every continuity.gold entry has a unique `name`")
    judge_fields = set(
        ((case.get("pass") or {}).get("judge") or {}).get("schema", {}).get("properties", {})
    ) - {"reason"}
    for entry in spec["gold"]:
        row = entry.get("row")
        by_step = entry.get("step") in taken if "step" in entry else False
        if "judged_by" in entry and entry["judged_by"] not in judge_fields:
            raise SystemExit(
                f"case {name}: continuity.gold entry {entry['name']!r} is judged_by {entry['judged_by']!r}, "
                f"which is not a field of the case's judge ({sorted(judge_fields)})"
            )
        keys = set(entry) - {"judged_by"}
        if keys == {"name", "step"} and by_step:
            continue
        if (
            keys == {"name", "row"}
            and isinstance(row, dict)
            and set(row) == {"collection", "where"}
            and isinstance(row["collection"], str)
            and row["collection"]
            and isinstance(row["where"], dict)
            and row["where"]
        ):
            continue
        raise SystemExit(
            f"case {name}: continuity.gold entry {entry.get('name')!r} is {{name, step}} naming a planted step, "
            "or {name, row: {collection, where}} with a collection name and a non-empty `where`; either may add "
            "`judged_by`, the judge field that says whether the answer used it"
        )


def _dated(value, today: dt.date):
    """A step's text with ``{day}`` and ``{day-1}`` to ``{day-7}`` read as the run's date and the days before it."""
    if isinstance(value, str):
        for back in range(MAX_DAYS_BACK, -1, -1):
            day = (today - dt.timedelta(days=back)).isoformat()
            value = value.replace(f"{{day-{back}}}" if back else "{day}", day)
        return value
    if isinstance(value, list):
        return [_dated(item, today) for item in value]
    if isinstance(value, dict):
        return {key: _dated(item, today) for key, item in value.items()}
    return value


def _plant(
    arm_side: ArmSide,
    vault: Path,
    work: Path,
    steps: Sequence[dict],
    today: dt.date,
    known: Mapping[str, Mapping] | None = None,
) -> list[dict]:
    """Plant ``steps`` in chunks; a step that replaces an earlier one names it by the path ``known`` or this call planted."""
    planted: list[dict] = []
    earlier = {key: page["path"] for key, page in (known or {}).items()}
    for start in range(0, len(steps), CHUNK):
        batch = []
        for step in _dated(list(steps[start : start + CHUNK]), today):
            if step["op"] == "supersede" and step["replaces"] in earlier:
                # Each arm-side process starts empty, so it cannot look up a step that an earlier process planted.
                step = {**step, "replaces": earlier[step["replaces"]]}
            batch.append(step)
        done = arm_side("steps", str(vault), str(work), stdin=json.dumps(batch), script=ARM)
        earlier |= {page["id"]: page["path"] for page in done}
        planted += done
    return planted


def _template_parts(
    spread: Mapping, now: dt.datetime, arm: Path, arm_env: Mapping | None
) -> dict | str:
    """Everything that decides the distractors' files, or why no template can be trusted to stand for a planting."""
    revision = distractor_template.product_revision(arm)
    if revision is None:
        # A page written by uncommitted product code is a page that no revision names.
        return "the arm's product code has uncommitted changes"
    return {
        "seed": spread["seed"],
        "count": spread["count"],
        "day": now.date().isoformat(),
        "arm_revision": revision,
        "arm_env": dict(sorted((arm_env or {}).items())),
        # The generator and the arm-side writer are this runner's code, which an arm other than this checkout does not carry.
        "writers": distractor_template.files_digest(Path(distractors.__file__), ARM),
    }


def _plant_distractors(spread: Mapping, arm_side: ArmSide, vault: Path, work: Path) -> None:
    """Plant the generated distractors alone, as a template's one planting."""
    now = dt.datetime.now(dt.UTC)
    _plant(
        arm_side,
        vault,
        work,
        distractors.generate(spread["seed"], spread["count"], now),
        now.date(),
    )


def plant(
    case: dict,
    arm_side: ArmSide,
    vault: Path,
    work: Path,
    *,
    arm: Path | None = None,
    arm_env: Mapping | None = None,
    run_arm_side: Callable[..., dict] | None = None,
) -> dict:
    """Plant the prior steps and the generated distractors, once, before the vault's indexes are built.

    A page written before any index exists is cheaper to plant than one written after, because the writers then skip
    index upkeep, so the seed order matters. The record keeps what the stages need: each planted page, the distractor
    count and seed, and the run's moment. With an ``arm`` the distractors come from a template planted once and laid
    as files (``distractor_template.py``); the case's own steps always go through the writers, into this unit.
    """
    spec = case["continuity"]
    now = dt.datetime.now(dt.UTC)
    started = time.perf_counter()
    spread = spec.get("distractors")
    laid = None
    if spread and arm is not None and run_arm_side is not None:
        parts = _template_parts(spread, now, arm, arm_env)
        laid = (
            {"state": "direct", "reason": parts}
            if isinstance(parts, str)
            else distractor_template.lay(
                parts,
                vault,
                lambda scratch: fresh_vault(scratch, arm, arm_env),
                lambda scratch, scratch_vault: _plant_distractors(
                    spread,
                    partial(run_arm_side, arm, scratch, arm_env=arm_env),
                    scratch_vault,
                    scratch / "work",
                ),
            )
        )
    direct = bool(spread) and (laid is None or laid["state"] == "direct")
    generated = distractors.generate(spread["seed"], spread["count"], now) if direct else []
    # The case's pages go in after the distractors, as the writes of a vault that already held the working days' pages.
    planted = _plant(arm_side, vault, work, [*generated, *spec.get("prior", ())], now.date())
    pages = {page["id"]: page for page in planted}
    spent = {}
    for page in planted:
        # A distractor's id is the generator's, so the split between the pages the case planted and the generated ones is exact.
        group = "distractors" if page["id"].startswith(distractors.ID_PREFIX) else "case"
        count, seconds = spent.get(group, (0, 0.0))
        spent[group] = (count + 1, round(seconds + page["seconds"], 1))
    return {
        "as_of": now.isoformat(timespec="seconds"),
        "distractors": spread,
        "distractors_template": laid,
        "plant_seconds": round(time.perf_counter() - started, 1),
        "plant_pages_and_seconds": spent,
        "pages": {
            key: page for key, page in pages.items() if not key.startswith(distractors.ID_PREFIX)
        },
    }


def plant_late(case: dict, arm_side: ArmSide, vault: Path, work: Path, record: dict) -> None:
    """Plant the ``late`` steps into the running session's vault and add their pages to the case's record."""
    late = case["continuity"]["late"]
    planted = _plant(
        arm_side, vault, work, late["steps"], dt.datetime.now(dt.UTC).date(), record["pages"]
    )
    record["pages"].update({page["id"]: page for page in planted})


def gold_pages(case: dict, record: Mapping, arm_side: ArmSide, vault: Path) -> list[dict]:
    """The case's gold pages as the reader takes them: a planted step's page, or the row the case's values name."""
    gold, wanted = [], []
    for entry in case["continuity"]["gold"]:
        if "step" in entry:
            page = record["pages"][entry["step"]]
            gold.append(
                {"name": entry["name"], "kind": "page", "path": page["path"], "ref": page["ref"]}
            )
        else:
            wanted.append({"name": entry["name"], **entry["row"]})
    if wanted:
        for found in arm_side("rows", str(vault), stdin=json.dumps(wanted), script=ARM):
            ids = [value for value in found["record_ids"] if value]
            # A row the values do not name exactly once is no gold: the reader would attribute some other row.
            if len(ids) != 1:
                raise RuntimeError(
                    f"continuity gold {found['name']!r} names {len(ids)} rows, not one"
                )
            gold.append(
                {
                    "name": found["name"],
                    "kind": "row",
                    "path": None,
                    "ref": None,
                    "record_id": ids[0],
                }
            )
    return gold


def attribute(
    case: dict,
    record: Mapping,
    arm_side: ArmSide,
    vault: Path,
    *,
    calls: Sequence[Mapping] | None,
    served: Sequence[str] | None,
    judged: bool | None,
    answer: str | None,
    recall_seconds: float | None = None,
    replies: Sequence[str] | None = None,
    verdict: Mapping | None = None,
) -> dict:
    """The stage report of a played or probed case: each gold page's stages beside the case's own figures.

    ``replies`` is the text of the session's recall replies; a played case reads them from its trace. ``verdict`` is the
    judge's fields: a gold entry's ``judged_by`` field is that page's ``integrated``, and the others take ``judged``.
    """
    if replies is None and calls is not None:
        replies = stage_attribution.recall_replies(calls)
    gold = gold_pages(case, record, arm_side, vault)
    facts = arm_side(
        "facts",
        str(vault),
        stdin=json.dumps({"gold": gold, "served": list(served or ())}),
        script=ARM,
    )
    fields = {
        entry["name"]: entry["judged_by"]
        for entry in case["continuity"]["gold"]
        if "judged_by" in entry
    }
    integrated = {
        page["name"]: (
            (verdict or {}).get(fields[page["name"]]) if page["name"] in fields else judged
        )
        for page in gold
    }
    return {
        "gold": stage_attribution.attribute(
            gold, facts, calls=calls, served=served, integrated=integrated, replies=replies
        ),
        "served_context_ids": list(served) if served is not None else None,
        # The size of each recall reply the session was served, and of the answer it gave.
        "recall_reply_characters": None if replies is None else [len(reply) for reply in replies],
        "answer_characters": None if answer is None else len(answer),
        "recall_seconds": recall_seconds,
        "distractors": record.get("distractors"),
        "distractors_template": record.get("distractors_template"),
        "as_of": record.get("as_of"),
        "planted": record["pages"],
    }

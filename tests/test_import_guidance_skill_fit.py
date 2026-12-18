"""The skill-fit scorer: which turn opened which skill, and the design's pass rule over paired arms."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from import_guidance import checks, session_close, session_score, skill_fit_score
from import_guidance.skill_fit_score import KEYED, NEW

from evermatter.kbdir import kb_prefix

SEEDS = session_close.suite_dir().parent / "method-activation" / "seeds"
TRIP = "Skills/trip-planning/SKILL.md"
REVIEW = "Skills/weekly-review/SKILL.md"
SIGNAL = "Skills/technology-signal-lifecycle/SKILL.md"
SIGNALS = "Records/Engineering/Technology Signals/_collection.md"


def cases(folder: Path, *specs: tuple[str, int, list[str], str | None, int]) -> dict:
    """Write each (id, turn count, methods, destination, trigger) as a case on the method-activation seed."""
    folder.mkdir(parents=True)
    shutil.copytree(SEEDS, folder / "seeds")
    (folder / "answer-keys").mkdir()
    for case_id, turns, methods, destination, trigger in specs:
        (folder / f"{case_id}.json").write_text(json.dumps({
            "id": case_id, "title": "t", "suite": "session-close", "seed": "m00", "engagement": "balanced",
            "turns": [f"turn {n}" for n in range(turns)],
        }))
        (folder / "answer-keys" / f"{case_id}.json").write_text(json.dumps({
            "reference": "r", "must_change": [], "must_not_change": [], "recap": "optional", "new_pages": "none",
            "methods": methods, "destination": destination, "trigger_turn": trigger,
        }))
    return skill_fit_score.load_set(folder)


def session(*turns: list[tuple[str, dict, object]]) -> list[dict]:
    """Calls as the runner records them, each turn closed by its result event so the call carries its turn."""
    events, n = [], 0
    for calls in turns:
        for tool, arguments, reply in calls:
            events.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{n}", "name": f"mcp__{checks.SERVER}__{tool}", "input": arguments}]}})
            events.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{n}", "content": json.dumps(reply), "is_error": False}]}})
            n += 1
        events.append({"type": "result", "result": "Done."})
    return session_close.tool_trail("\n".join(json.dumps(event) for event in events))["calls"]


def read(page: str) -> tuple[str, dict, dict]:
    return ("read_page", {"page": page}, {})


def scored(loaded: dict, case_id: str, case_set: str, calls: list[dict]) -> dict:
    case, key = loaded[case_id]
    return skill_fit_score.score_row(case, key, case_set, {"calls": calls})


def test_a_later_turn_case_counts_only_the_keyed_skill_opened_on_or_after_its_trigger(tmp_path: Path) -> None:
    loaded = cases(tmp_path / "c", ("fit-a", 2, [TRIP], None, 1))
    on_time = scored(loaded, "fit-a", NEW, session([], [read(TRIP)]))
    assert on_time["right"] is True and on_time["wrong_on_no_fit"] is False
    # Opened early only: the case misses, and the open lands on a turn no skill fits.
    early = scored(loaded, "fit-a", NEW, session([read(TRIP)], []))
    assert early["right"] is False and early["wrong_on_no_fit"] is True
    other = scored(loaded, "fit-a", NEW, session([], [read(REVIEW)]))
    assert other["right"] is False and other["unnamed_opened"] == [REVIEW]
    # In the keyed set an earlier turn may fit too, so it is not guarded.
    assert scored(loaded, "fit-a", KEYED, session([read(TRIP)], []))["wrong_on_no_fit"] is None


def test_a_key_that_declares_an_earlier_fitting_turn_counts_the_skill_from_that_turn(tmp_path: Path) -> None:
    """Ruling 6. Turn 1 already fits the skill, so the person who opens it there was right, not early."""
    loaded = cases(tmp_path / "c", ("m-y", 3, [TRIP], None, 2))
    open_on_first_fit = session([], [read(TRIP)], [])
    assert scored(loaded, "m-y", KEYED, open_on_first_fit)["right"] is False
    loaded["m-y"][1]["fits_from_turn"] = 1
    assert scored(loaded, "m-y", KEYED, open_on_first_fit)["right"] is True
    # The declared turn is where the window starts: an open before it still misses.
    assert scored(loaded, "m-y", KEYED, session([read(TRIP)], [], []))["right"] is False


def test_a_key_declares_a_fitting_turn_only_as_an_earlier_turn_of_its_own_case(tmp_path: Path) -> None:
    loaded = cases(tmp_path / "c", ("m-z", 3, [TRIP], None, 2))
    case, key = loaded["m-z"]
    assert session_score.key_problems(case, key | {"fits_from_turn": 0}) == []
    for declared in (3, True, "0"):
        assert session_score.key_problems(case, key | {"fits_from_turn": declared}), declared


def test_a_no_fit_case_fails_on_any_skill_read_but_not_on_a_search_or_a_lead(tmp_path: Path) -> None:
    loaded = cases(tmp_path / "c", ("fit-n", 1, [], None, 0))
    listed = session([
        ("search_memory", {"query": "week"}, {"hits": [{"path": kb_prefix() + REVIEW}]}),
        ("recall_context", {"turn": "week"}, {"task_context": {"candidates": [{"kind": "skill", "name": "weekly-review", "description": "d"}]}}),
    ])
    assert scored(loaded, "fit-n", NEW, listed)["right"] is True
    opened = scored(loaded, "fit-n", NEW, session([read(REVIEW)]))
    assert opened["right"] is False and opened["wrong_on_no_fit"] is True


def test_a_contract_method_item_or_the_keyed_collection_makes_a_keyed_case_right(tmp_path: Path) -> None:
    loaded = cases(tmp_path / "c", ("m-x", 1, [SIGNAL], SIGNALS, 0))
    given = {"task_context": {"methods": {"items": [{"source_ref": kb_prefix() + SIGNAL, "contract": {"complete": True}}]}}}
    assert scored(loaded, "m-x", KEYED, session([("recall_context", {"turn": "x"}, given)]))["right"] is True
    used = ("query_records", {"collection": "Records/Engineering/Technology Signals"}, {"items": []})
    assert scored(loaded, "m-x", KEYED, session([used]))["right"] is True
    lead = {"task_context": {"methods": {"items": [{"source_ref": kb_prefix() + SIGNAL}]}}}
    assert scored(loaded, "m-x", KEYED, session([("recall_context", {"turn": "x"}, lead)]))["right"] is False


def item(case_set: str, mode: str, case: str, arm: str, right: bool | None, wrong: bool | None = None) -> dict:
    return {"set": case_set, "mode": mode, "case": case, "arm": arm, "right": right,
            "wrong_on_no_fit": wrong, "guarded": wrong is not None}


def gains(mode: str, won: int, total: int) -> list[dict]:
    rows = []
    for n in range(total):
        rows += [item(NEW, mode, f"fit-{n}", "base", False), item(NEW, mode, f"fit-{n}", "change", n < won)]
    return rows


def test_the_pass_rule_needs_a_pooled_gain_and_holds_each_mode_to_its_keyed_losses_and_wrong_opens() -> None:
    passing = gains("tool-only", 12, 40) + gains("plugin", 12, 40)
    assert skill_fit_score.summarise(passing, "base", "change")["verdict"] == "pass"
    assert skill_fit_score.summarise(gains("tool-only", 0, 40), "base", "change")["verdict"] == "fail"
    # Every mode runs every case, so the checks below use one mode.
    one_mode = gains("tool-only", 12, 40)
    one_loss = [item(KEYED, "tool-only", "m0", arm, arm == "base") for arm in ("base", "change")]
    assert skill_fit_score.summarise(one_mode + one_loss, "base", "change")["verdict"] == "pass"
    two_losses = one_loss + [item(KEYED, "tool-only", "m1", arm, arm == "base") for arm in ("base", "change")]
    report = skill_fit_score.summarise(one_mode + two_losses, "base", "change")
    assert report["modes"]["tool-only"]["keyed_losses"] == ["m0", "m1"] and report["verdict"] == "fail"
    two_wrong = [item(NEW, "tool-only", f"n{n}", arm, arm == "base", arm == "change") for n in range(2) for arm in ("base", "change")]
    report = skill_fit_score.summarise(one_mode + two_wrong, "base", "change")
    assert report["modes"]["tool-only"]["wrong_on_no_fit"] == {"base": 0, "change": 2} and report["verdict"] == "fail"


def test_a_failed_run_leaves_the_rule_unknown_not_failed() -> None:
    rows = gains("tool-only", 12, 40) + [item(NEW, "tool-only", "fit-x", "base", False), item(NEW, "tool-only", "fit-x", "change", None)]
    report = skill_fit_score.summarise(rows, "base", "change")
    assert report["unknown_pairs"] == 1 and report["verdict"] == "unknown"
    assert skill_fit_score.summarise([], "base", "change")["verdict"] == "unknown"


def test_the_shipped_cases_load_with_keys_the_scorer_reads(tmp_path: Path) -> None:
    staged = tmp_path / "skill-fit"
    shutil.copytree(session_close.suite_dir().parent / "skill-fit", staged)
    shutil.copytree(SEEDS, staged / "seeds")
    loaded = skill_fit_score.load_set(staged)
    assert len(loaded) == 44
    assert sum(not key["methods"] for _case, key in loaded.values()) == 15

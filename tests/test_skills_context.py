"""Vault skills and Records collections served as session context: what each caller is told, when, and what it may see."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
import sqlite3
import uuid
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from _public_call import public_call
from conftest import FIXTURE_VAULT, initialize_vault_state_offline
from fastmcp import Client
from test_activate_context_surface import _surface_server
from test_context_catalogue import _built, _seed, _write
from test_domain_profiles import GAMES_TURN, GENERAL_TURN, _seed_profiles
from test_domain_profiles import _activate as _activate_profiles
from test_domain_profiles import _set_budgets as _set_profile_budgets
from test_governance_bridges import _write_bridge_fixture
from test_governance_egress import _external, _reset_caches
from test_working_set_index import _seed_planning
from test_working_set_withheld_twins import _withhold

from evermatter import (
    activation_conventions,
    call_spans,
    commands,
    context_catalogue,
    context_views,
    find_corpus,
    lexstore,
    memory_refs,
    query_log,
    recall_summary,
    request_budget,
    served_context,
    skills_context,
    state_migration,
    vault,
    vault_skills,
    working_set_runtime,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import lifecycle, principal
from evermatter.writer_lease import invoke_command

KB = "Knowledge Base"
ZETA = f"{KB}/Skills/zeta/SKILL.md"
ALPHA = f"{KB}/Notes/Insights/alpha/SKILL.md"
MID = f"{KB}/Projects/Harbour Ops/runbooks/mid/SKILL.md"
TURN = "Keep a source"
# A turn that names no skill, yet one skill's trigger text covers.
NO_SKILL_NAMED = "how should the engine be tuned"


def _skill(root: Path, rel: str, name: str, description: str, body: str = "Steps.\n") -> None:
    _write(root, rel, f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\n{body}")


def _refresh(root: Path) -> None:
    lexstore.ensure_fresh(root)
    _built(root).close()
    _reset_caches()
    working_set_runtime.reset_caches_for_tests()


@pytest.fixture
def skills_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed(tmp_path)
    _skill(tmp_path, ZETA, "zeta", "Use when tuning the zeta engine. Never otherwise.", "Steps for the zeta engine tuning.\n")
    _skill(tmp_path, ALPHA, "alpha", "Use when [[mooring-lines]] are rated. Ask first.")
    _skill(tmp_path, MID, "mid", "Use when planning a passage.")
    _write(tmp_path, f"{KB}/Sources/raw/SKILL.md", "---\nname: raw\ndescription: Captured text.\n---\n\n# raw\n")
    _write(tmp_path, f"{KB}/Skills/bad/SKILL.md", "---\nname: bad\n---\n\n# bad\n")
    initialize_vault_state_offline(tmp_path, source="skills fixture")
    _refresh(tmp_path)
    with principal.library_scope():
        yield tmp_path


def _activate(root: Path, caller=None, **kwargs):
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
    kwargs.setdefault("turn", TURN)
    kwargs.setdefault("max_chars", 2000)
    with principal.request_scope(caller or principal.owner_principal(surface="library")):
        return invoke_command(command, root, **kwargs)


def _names(block: dict) -> list[str]:
    return [item["name"] for item in block["items"]]


def test_first_turn_lists_the_visible_skills_in_name_order(skills_vault):
    block = _activate(skills_vault)["skills"]

    assert block["state"] == "ready" and block["omitted"] == 0
    assert _names(block) == ["alpha", "mid", "zeta"]
    assert [item["ref"] for item in block["items"]] == [ALPHA, MID, ZETA]
    assert block["items"][0]["summary"] == "Use when are rated."


def test_a_later_turn_with_the_continuity_token_repeats_no_item(skills_vault):
    first = _activate(skills_vault)

    second = _activate(skills_vault, continuity=first["continuity"])

    assert second["skills"] == {
        "state": "unchanged", "generation": first["skills"]["generation"], "items": [], "omitted": 0,
    }


def test_a_token_from_before_skills_receives_the_full_catalogue(skills_vault):
    """A continuity token minted without a skills generation is owed the block, as a new conversation is."""
    first = _activate(skills_vault)
    token = first["continuity"]
    payload = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    assert payload.pop("skills_generation") == first["skills"]["generation"]
    legacy = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")

    second = _activate(skills_vault, continuity=legacy)

    assert second["skills"]["state"] == "ready" and _names(second["skills"]) == ["alpha", "mid", "zeta"]


def test_an_edited_skill_reaches_the_next_turn_under_a_new_generation(skills_vault):
    first = _activate(skills_vault)
    _skill(skills_vault, MID, "mid", "Use when planning a long passage.")
    _refresh(skills_vault)

    second = _activate(skills_vault, continuity=first["continuity"])

    assert second["skills"]["state"] == "ready"
    assert second["skills"]["generation"] != first["skills"]["generation"]
    assert {item["name"]: item["summary"] for item in second["skills"]["items"]}["mid"] == "Use when planning a long passage."


def test_the_off_switch_removes_the_block(skills_vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_ACTIVATION_SKILLS", "off")

    assert "skills" not in _activate(skills_vault)


def test_a_skills_failure_leaves_the_map_and_turn_context_available(skills_vault, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError("fixture skills projection unavailable")

    monkeypatch.setattr(skills_context, "compile_listing", unavailable)

    packet = _activate(skills_vault)

    assert packet["abstained"] is False and "map" in packet and "turn_slice" in packet
    assert packet["skills"] == {"state": "unavailable", "generation": None, "items": [], "omitted": None}


def test_the_listing_survives_a_request_whose_turn_stages_run_out_of_time(skills_vault, monkeypatch):
    """A slow turn (a registry rebuild, a loaded host) must not cost the listing.

    Without a listing a client that loads no skills of its own is offered none, so the listing compiles before
    the turn stages. Here the request's time runs out once the turn slice starts.
    """
    from evermatter import working_set

    spent = {"out": False}
    turn_slice = context_views._turn_slice

    def slow_slice(*args, **kwargs):
        spent["out"] = True
        return turn_slice(*args, **kwargs)

    exhausted = working_set.budget_exhausted
    monkeypatch.setattr(context_views, "_turn_slice", slow_slice)
    monkeypatch.setattr(working_set, "budget_exhausted", lambda stage, **kwargs: spent["out"] or exhausted(stage, **kwargs))

    packet = _activate(skills_vault)

    assert spent["out"]
    assert packet["skills"]["state"] == "ready"
    assert {"alpha", "mid", "zeta"} <= set(_names(packet["skills"]))


def test_the_skills_block_takes_nothing_from_the_turn_allowance(skills_vault, monkeypatch):
    with_skills = _activate(skills_vault)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_SKILLS", "off")
    without = _activate(skills_vault)

    assert with_skills["skills"]["state"] == "ready"
    # The pointer at the catalogue is turn protocol prose, charged like any `next_action`; the block itself is not.
    def turn_chars(packet):
        return packet["budget"]["used_chars"] - len((packet.get("next_action") or {}).get("say", ""))

    assert turn_chars(with_skills) == turn_chars(without)
    assert with_skills["map"] == without["map"]


def test_a_skill_that_retrieval_leads_to_is_a_lead_and_the_catalogue_is_the_pointer(skills_vault):
    """Without a method-fit judgment, a retrieval rank is no reason to tell the agent to read a skill first."""
    packet = _activate(skills_vault, turn=NO_SKILL_NAMED)

    task = packet["task_context"]
    assert ZETA in [item["source_ref"] for item in task["candidates"]]
    assert task["methods"]["items"] == []
    assert ZETA in [item["ref"] for item in packet["skills"]["items"]]
    assert packet["next_action"]["state"] == "skill_check"


def test_a_skill_lead_after_the_catalogue_turn_still_reaches_the_agent_marked_as_a_skill(skills_vault):
    """The catalogue arrives once per conversation, so a later turn's lead must say it is a skill, and no more."""
    first = _activate(skills_vault)
    later = _activate(skills_vault, turn=NO_SKILL_NAMED, continuity=first["continuity"])

    assert later["skills"]["state"] == "unchanged"
    (lead,) = [item for item in later["task_context"]["candidates"] if item["source_ref"] == ZETA]
    assert (lead["kind"], lead["name"]) == ("skill", "zeta") and "description" not in lead
    assert 'task lead: skill "zeta":' in hook._format_task_context(later["task_context"], 4000)


def test_native_skills_leave_the_catalogue_but_a_task_still_leads_to_them(skills_vault):
    packet = _activate(skills_vault, turn=NO_SKILL_NAMED, native_skills=["zeta", 5, ""])

    assert _names(packet["skills"]) == ["alpha", "mid"]
    assert packet["skills"]["omitted"] == 0
    assert ZETA in [item["source_ref"] for item in packet["task_context"]["candidates"]]
    assert packet["task_context"]["methods"]["items"] == []


def test_a_caller_who_cannot_see_a_skill_is_told_nothing_of_it(skills_vault):
    _withhold(skills_vault, MID, ceiling=0)
    _refresh(skills_vault)
    restricted = _activate(skills_vault, caller=_external())["skills"]

    (skills_vault / MID).unlink()
    _refresh(skills_vault)
    two_skill_vault = _activate(skills_vault, caller=_external())["skills"]

    assert _names(restricted) == ["alpha", "zeta"] and restricted["omitted"] == 0
    assert restricted["generation"] == two_skill_vault["generation"]


@pytest.mark.parametrize("waits", ["for a fold that was put off", "for a fold that failed"])
def test_a_skill_that_waits_for_the_catalogue_is_told_only_to_a_caller_who_can_see_it(skills_vault, monkeypatch, waits):
    _withhold(skills_vault, MID, ceiling=0)
    _refresh(skills_vault)
    settled = _activate(skills_vault, caller=_external())["skills"]
    assert settled["state"] == "ready", "control"

    if waits == "for a fold that failed":
        context_catalogue._mark_behind(skills_vault, [MID])
    else:
        owed = {MID: context_catalogue.PENDING_CHANGED}
        monkeypatch.setattr(context_catalogue.ContextCatalogue, "pending", lambda self: owed)

    assert _activate(skills_vault)["skills"]["state"] == "behind"
    assert _activate(skills_vault, caller=_external())["skills"] == settled


@pytest.mark.parametrize(("description", "listed"), [
    ("Plan evening capacity.", True),
    ("Plan evening capacity. Nights stay out.", True),
    ("Plan evening capacity from Shift plan. Nights stay out.", False),
])
def test_a_summary_cut_inside_the_title_of_a_bridges_source_is_not_listed(skills_vault, description, listed):
    """The cut left half of a withheld source's title, which the strip of an approved bridge does not recognise."""
    _write_bridge_fixture(
        skills_vault, approval=True, review="2099-12-01", bridge_path=f"{KB}/Skills/evenings/SKILL.md",
        source_title="Shift plan. Nights", bridge_sources=(
            f"  - '[[{KB}/Notes/Research/Health/private-source]]'\nname: evenings\ndescription: {description}\n"
        ),
    )
    _refresh(skills_vault)

    assert ("evenings" in _names(_activate(skills_vault, caller=_external())["skills"])) is listed


@pytest.mark.parametrize(("when", "listed"), [("Read the rota first.", True), ("Read Shift plan. Nights first.", False)])
def test_a_bridges_skill_whose_when_to_use_names_its_withheld_source_is_not_listed(skills_vault, when, listed):
    """The listing serves `when_to_use` as `when`, and egress decided only the name and the summary."""
    _write_bridge_fixture(
        skills_vault, approval=True, review="2099-12-01", bridge_path=f"{KB}/Skills/evenings/SKILL.md",
        source_title="Shift plan. Nights", bridge_sources=(
            f"  - '[[{KB}/Notes/Research/Health/private-source]]'\nname: evenings\ndescription: Plan evening capacity.\n"
            f"when_to_use: {when}\n"
        ),
    )
    _refresh(skills_vault)

    assert ("evenings" in _names(_activate(skills_vault, caller=_external())["skills"])) is listed


def test_a_store_enrolled_vault_serves_a_skill_page_that_has_an_identity(skills_vault):
    """A release-gated vault withholds a unit that names its page only by path, so an identified skill must stay served."""
    _write(
        skills_vault, ZETA,
        "---\nname: zeta\ndescription: Use when tuning the zeta engine.\nexomem_id: 0b5f3a52-4c1e-4d8e-9a8f-2f7c1d9e6a10\n---\n\n# zeta\n",
    )
    state_migration.record_collection_store_compatibility(skills_vault, authority_check=lambda: True)
    _refresh(skills_vault)

    block = _activate(skills_vault)["skills"]

    assert block["state"] == "ready"
    zeta = next(item for item in block["items"] if item["name"] == "zeta")
    assert zeta["ref"] == memory_refs.memory_ref("0b5f3a52-4c1e-4d8e-9a8f-2f7c1d9e6a10")


def test_a_catalogue_from_before_skills_rebuilds_and_lists_them(skills_vault):
    catalogue = context_catalogue.ContextCatalogue(skills_vault)
    catalogue.close()
    db = sqlite3.connect(catalogue.path)
    db.execute("DROP INDEX entries_skill")
    db.execute("ALTER TABLE entries DROP COLUMN skill")
    db.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")
    db.commit()
    db.close()

    rebuilt = _built(skills_vault)
    try:
        listed = {entry.skill for entry in rebuilt.entries_by_id(rebuilt.skill_ids())}
    finally:
        rebuilt.close()

    assert listed == {"alpha", "mid", "zeta"}


def test_catalogue_update_rechecks_the_same_page_bytes_after_a_fold_basis_upgrade(skills_vault, monkeypatch):
    _write(skills_vault, ZETA, (
        "---\nname: zeta\ndescription: Check merged settings.\n"
        "defaults: &defaults {mode: normal, label: example}\n"
        "settings: {<<: *defaults, mark: checked}\n---\n\n# Check\n"
    ))
    _refresh(skills_vault)
    catalogue = context_catalogue.ContextCatalogue(skills_vault)
    try:
        assert catalogue.built()
        assert {entry.skill for entry in catalogue.entries_by_id(catalogue.skill_ids())} == {"alpha", "mid", "zeta"}

        monkeypatch.setattr(context_catalogue, "FOLD_BASIS", context_catalogue.FOLD_BASIS + 1)
        monkeypatch.setattr(vault, "_YAML_MERGE_PAIRS", 3)
        find_corpus.CACHE.clear()
        lexstore.ensure_fresh(skills_vault)

        assert not catalogue.built()
        catalogue.update()

        assert catalogue.built()
        assert {entry.skill for entry in catalogue.entries_by_id(catalogue.skill_ids())} == {"alpha", "mid"}
    finally:
        catalogue.close()


def _set_budgets(root: Path, **budgets: int) -> None:
    path = activation_conventions.override_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"schema_version": 1, "budgets": budgets}), encoding="utf-8")
    activation_conventions.clear_cache()


def test_a_vault_without_an_override_keeps_the_shipped_skill_bounds(skills_vault):
    kept, cut = "Use when " + "planning " * 16 + "a passage.", "Use when " + "planning " * 40 + "a passage."
    _skill(skills_vault, MID, "mid", kept)
    _skill(skills_vault, ALPHA, "alpha", cut)
    _refresh(skills_vault)

    summaries = {item["name"]: item["summary"] for item in _activate(skills_vault)["skills"]["items"]}

    assert len(kept) < 200 < len(cut)
    assert summaries["mid"] == kept
    assert len(summaries["alpha"]) <= 200 and summaries["alpha"].endswith("planning…")


def test_a_vault_sets_the_size_of_its_skills_block(skills_vault):
    whole = _activate(skills_vault)["skills"]
    one_line = skills_context.vault_skills.chars({"items": whole["items"][:1]})
    _set_budgets(skills_vault, skills_max_chars=one_line)

    block = _activate(skills_vault)["skills"]

    assert _names(block) == ["alpha"]
    assert block["names"] == {"skill": ["mid", "zeta"]} and block["omitted"] == 0
    assert block["generation"] != whole["generation"]


def test_a_vault_sets_the_length_of_each_skill_summary(skills_vault):
    _skill(skills_vault, MID, "mid", "Use when " + "planning " * 40 + "a passage.")
    _refresh(skills_vault)
    _set_budgets(skills_vault, skill_summary_max_chars=60)

    summary = {item["name"]: item["summary"] for item in _activate(skills_vault)["skills"]["items"]}["mid"]

    assert len(summary) <= 60 and summary.endswith("planning…")


def test_an_invalid_skill_bound_keeps_the_shipped_one_and_is_reported(skills_vault):
    _set_budgets(skills_vault, skills_max_chars=99999)

    packet = _activate(skills_vault)

    assert _names(packet["skills"]) == ["alpha", "mid", "zeta"]
    findings = packet["generation"]["conventions_findings"]
    assert [(finding["code"], finding["field"]) for finding in findings] == [("invalid_budget", "budgets.skills_max_chars")]


def test_the_shipped_bound_lists_a_vault_of_25_skills_whole_before_collections(skills_vault):
    # An ordinary vault of skills with full-length summaries: under the shipped bound none is cut to a name.
    for index in range(25):
        _skill(
            skills_vault, f"{KB}/Skills/craft-{index:02d}/SKILL.md", f"craft-{index:02d}",
            f"Use when the harbour crew plans craft job {index:02d}, then " + "check the tide table, the mooring lines and the crane log, " * 4,
        )
    _collection(skills_vault, "Depot Stock", "Depot stock", DEPOT_BODY)
    _collection(skills_vault, "Crane Log", "Crane log", "Lifts by the harbour crane.")
    _refresh(skills_vault)

    block = _activate(skills_vault)["skills"]
    skills = [item for item in block["items"] if item["kind"] == "skill"]

    assert len(skills) == 28 and all(len(item["summary"]) >= 190 for item in skills if item["name"].startswith("craft-"))
    assert block["items"][: len(skills)] == skills
    assert "skill" not in block.get("names", {})

# --------------------------------------------------------------------------- #
# Records collections beside the skills
# --------------------------------------------------------------------------- #

DEPOT_BODY = "Observations of depot stock. Never edit a past row.\n\n## States\n\nA closed row needs evidence."


def _collection(root: Path, folder: str, title: str, body: str, topics: tuple[str, ...] = ()) -> str:
    """A Records collection manifest at `Records/<folder>`; `topics` is the field a domain registry resolves."""
    declared = f"topics: [{', '.join(topics)}]\n" if topics else ""
    (root / KB / "Records" / folder / "Items").mkdir(parents=True, exist_ok=True)
    return _write(
        root, f"{KB}/Records/{folder}/_collection.md",
        f"---\ntype: collection\nexomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, title)}\ntitle: {title}\n"
        "semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\n"
        "storage:\n  strategy: markdown-items\n  source: Items\n  format_version: 1\n"
        "item_schema:\n  natural_key: [observed_on]\n  fields:\n    observed_on: {type: date, required: true}\n"
        f"{declared}---\n\n{body}\n",
    )


def _read(root: Path, ref: str) -> dict:
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "read_memory")
    with principal.request_scope(principal.owner_principal(surface="library")):
        return invoke_command(command, root, path=ref)


def test_a_records_collection_is_listed_after_the_skills_with_its_kind_name_summary_and_ref(skills_vault):
    manifest = _collection(skills_vault, "Depot Stock", "Depot stock", DEPOT_BODY)
    _refresh(skills_vault)

    block = _activate(skills_vault)["skills"]

    assert [(item["kind"], item["name"]) for item in block["items"]] == [
        ("skill", "alpha"), ("skill", "mid"), ("skill", "zeta"), ("collection", "Depot stock"),
    ]
    collection = block["items"][-1]
    assert collection["summary"] == "Observations of depot stock."
    opened = _read(skills_vault, collection["ref"])
    assert opened["path"] == manifest and "A closed row needs evidence." in opened["body"]


def test_a_collection_that_left_or_changed_is_not_listed_as_it_was_before_the_index_follows(skills_vault, monkeypatch):
    """Catches a listing whose rows are older than the vault: a managed runtime brings them forward in the background."""
    gone = _collection(skills_vault, "Depot Stock", "Depot stock", DEPOT_BODY)
    changed = _collection(skills_vault, "Crane Log", "Crane log", "Lifts by the harbour crane.")
    _refresh(skills_vault)
    listed = {item["name"]: item["summary"] for item in _activate(skills_vault)["skills"]["items"]}
    assert listed["Depot stock"] and listed["Crane log"] == "Lifts by the harbour crane.", "control: both are listed"
    monkeypatch.setattr(context_catalogue, "_managed", lambda: True)
    monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_kwargs: False)

    (skills_vault / gone).unlink()
    page = skills_vault / changed
    page.write_text(page.read_text(encoding="utf-8").replace("Lifts by", "Repairs of"), encoding="utf-8")

    block = _activate(skills_vault)["skills"]
    now = {item["name"]: item["summary"] for item in block["items"]}
    assert "Depot stock" not in now and now["Crane log"] == "Repairs of the harbour crane."


def test_a_planning_collection_is_not_listed_because_only_records_collections_are(skills_vault):
    _collection(skills_vault, "Depot Stock", "Depot stock", DEPOT_BODY)
    _write(skills_vault, f"{KB}/log.md", "# Log\n")  # Planning writes need the activity log.
    _seed_planning(skills_vault)
    _refresh(skills_vault)

    names = _names(_activate(skills_vault)["skills"])

    assert "Depot stock" in names and len(names) == 4


def test_a_collection_the_caller_cannot_see_changes_no_item_count_or_generation(skills_vault):
    hidden = _collection(skills_vault, "Depot Stock", "Depot stock", DEPOT_BODY)
    _withhold(skills_vault, hidden, ceiling=0)
    _refresh(skills_vault)
    restricted = _activate(skills_vault, caller=_external())["skills"]

    (skills_vault / hidden).unlink()
    _refresh(skills_vault)
    without_collection = _activate(skills_vault, caller=_external())["skills"]

    assert _names(restricted) == ["alpha", "mid", "zeta"] and restricted["omitted"] == 0
    assert restricted["generation"] == without_collection["generation"]


def test_native_skills_omit_only_skills_so_a_collection_with_a_native_name_stays(skills_vault):
    _collection(skills_vault, "Depot Stock", "zeta", DEPOT_BODY)
    _refresh(skills_vault)

    block = _activate(skills_vault, native_skills=["zeta"])["skills"]

    assert [(item["kind"], item["name"]) for item in block["items"]] == [
        ("skill", "alpha"), ("skill", "mid"), ("collection", "zeta"),
    ]


def test_advice_tells_the_agent_to_open_a_covering_item_and_is_sent_only_with_items(skills_vault):
    first = _activate(skills_vault)
    later = _activate(skills_vault, continuity=first["continuity"])
    for skill in (ZETA, ALPHA, MID):
        (skills_vault / skill).unlink()
    _refresh(skills_vault)
    emptied = _activate(skills_vault)

    advice = first["skills"]["advice"]
    assert "skills and collections" in advice and "read_memory" in advice and "existing authority" in advice
    assert "advice" not in later["skills"] and later["skills"]["state"] == "unchanged"
    assert emptied["skills"]["state"] == "empty" and "advice" not in emptied["skills"]


def test_a_failed_optional_block_does_not_cost_the_catalogue_its_only_pointer(skills_vault, monkeypatch):
    """The catalogue comes once, so a move to search that replaces its pointer loses the skills for the conversation."""
    from evermatter import stance

    def broken(*args, **kwargs):
        raise RuntimeError("the stance could not be read")

    monkeypatch.setattr(stance, "compile_block", broken)
    packet = _activate(skills_vault, turn="Quokka xylophone?")

    assert packet["user_summary"].startswith("Memory did not finish searching")
    assert packet["next_action"]["state"] == "skill_check"


def test_the_turn_that_receives_the_catalogue_is_pointed_at_it_first(skills_vault):
    """A tool-only client follows `next_action`: on the catalogue's turn it checks the catalogue, not retrieval leads."""
    first = _activate(skills_vault)
    later = _activate(skills_vault, continuity=first["continuity"])

    assert first["skills"]["state"] == "ready"
    assert first["next_action"]["state"] == "skill_check" and first["next_action"]["tool"] == "read_memory"
    assert later["skills"]["state"] == "unchanged"
    assert (later.get("next_action") or {}).get("state") != "skill_check"


# --------------------------------------------------------------------------- #
# A catalogue that overflows its bound keeps its listing and names the turn's items beside it
# --------------------------------------------------------------------------- #


def _one_item_bound(root: Path, items: list[dict], *, names_chars: int = 0) -> None:
    """Set the vault's bound to its longest line, so exactly one item is listed and `omitted` counts the others.

    The profile budgets stay, or the profile floor would fall back to the shipped one and touch no domain. The names
    of unlisted items are off unless `names_chars` allows them, so the turn's items are tested on their own.
    """
    _set_profile_budgets(
        root, skills_max_chars=max(vault_skills.chars({"items": [item]}) for item in items), skills_names_max_chars=names_chars,
    )


def _topic_skill(root: Path, name: str, *topics: str) -> str:
    rel = f"{KB}/Skills/{name}/SKILL.md"
    declared = f"topics: [{', '.join(topics)}]\n" if topics else ""
    _write(root, rel, f"---\nname: {name}\ndescription: Use when {name} applies.\n{declared}---\n\n# {name}\n\nSteps.\n")
    return rel


@pytest.fixture
def domain_vault(tmp_path, monkeypatch):
    """A registry with media > games, music and cooking, a profile page for each, and no skill or collection yet."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed_profiles(tmp_path)
    _set_profile_budgets(tmp_path)
    initialize_vault_state_offline(tmp_path, source="catalogue overflow fixture")
    with principal.library_scope():
        yield tmp_path


def _turn(block: dict) -> list[str]:
    return [item["name"] for item in block.get("turn_items") or ()]


def _listed(root: Path, turn: str, items: list[tuple[str, str]], touched: list[str]) -> dict:
    """The catalogue for `turn` when only one of `items` (kind, name) fits.

    Asserts that the whole catalogue held every item first, and that the turn touched exactly `touched` (the domain
    profiles served, nearest first), so the order under test comes from the reading and not from a stray match.
    """
    _refresh(root)
    whole = _activate_profiles(root, turn)["skills"]
    assert sorted((item["kind"], item["name"]) for item in whole["items"]) == sorted(items) and whole["omitted"] == 0
    _one_item_bound(root, whole["items"])
    packet = _activate_profiles(root, turn)
    assert [entry["domain"] for entry in packet["domain_profiles"]["profiles"]] == touched
    return packet["skills"]


# The names share no word with the turns, so a lexical match of the turn never reaches a skill page on its own.
def test_an_overflowing_catalogue_names_the_unlisted_item_of_the_touched_domain_for_the_turn(domain_vault):
    _topic_skill(domain_vault, "alpha-pantry", "cooking")
    _topic_skill(domain_vault, "zulu-lantern", "games")

    block = _listed(domain_vault, GAMES_TURN, [("skill", "alpha-pantry"), ("skill", "zulu-lantern")], ["games", "media"])

    assert _names(block) == ["alpha-pantry"] and block["omitted"] == 1
    assert _turn(block) == ["zulu-lantern"]


def test_an_overflowing_catalogue_names_an_unlisted_collection_of_the_touched_domain(domain_vault):
    _topic_skill(domain_vault, "alpha-pantry", "cooking")
    _collection(domain_vault, "Game Nights", "Zulu evenings", "Tabletop evenings and who won.", topics=("games",))

    block = _listed(domain_vault, GAMES_TURN, [("skill", "alpha-pantry"), ("collection", "Zulu evenings")], ["games", "media"])

    assert _names(block) == ["alpha-pantry"] and block["omitted"] == 1
    assert _turn(block) == ["Zulu evenings"]


def test_an_overflowing_catalogue_names_an_item_of_the_ancestor_domain_of_the_touched_one(domain_vault):
    _topic_skill(domain_vault, "alpha-pantry", "cooking")
    _topic_skill(domain_vault, "zulu-shelves", "media")

    block = _listed(domain_vault, GAMES_TURN, [("skill", "alpha-pantry"), ("skill", "zulu-shelves")], ["games", "media"])

    assert _names(block) == ["alpha-pantry"] and block["omitted"] == 1
    assert _turn(block) == ["zulu-shelves"]


def test_an_overflowing_catalogue_with_no_touched_domain_names_no_turn_items(domain_vault):
    _topic_skill(domain_vault, "alpha-pantry", "cooking")
    _topic_skill(domain_vault, "zulu-lantern", "games")

    block = _listed(domain_vault, GENERAL_TURN, [("skill", "alpha-pantry"), ("skill", "zulu-lantern")], [])

    assert _names(block) == ["alpha-pantry"] and block["omitted"] == 1
    assert "turn_items" not in block


def test_a_catalogue_that_fits_ignores_the_turn_and_stays_unchanged_across_turns(domain_vault):
    _topic_skill(domain_vault, "alpha-pantry", "cooking")
    _topic_skill(domain_vault, "zulu-lantern", "games")
    _refresh(domain_vault)

    games = _activate_profiles(domain_vault, GAMES_TURN)
    general = _activate_profiles(domain_vault, GENERAL_TURN)
    next_turn = _activate_profiles(domain_vault, GENERAL_TURN, continuity=games["continuity"])

    assert _names(games["skills"]) == _names(general["skills"]) == ["alpha-pantry", "zulu-lantern"]
    assert games["skills"]["generation"] == general["skills"]["generation"]
    assert next_turn["skills"]["state"] == "unchanged"


def test_an_overflowing_catalogue_names_the_page_the_task_context_reached_when_no_domain_is_touched(skills_vault):
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    _one_item_bound(skills_vault, whole["items"])

    block = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]

    assert _names(whole) == ["alpha", "mid", "zeta"]
    assert _names(block) == ["alpha"] and block["omitted"] == 2
    assert _turn(block) == ["zeta"]


def test_an_item_of_the_touched_domain_outranks_an_item_the_task_context_reached(skills_vault):
    _write(skills_vault, ZETA, "---\nname: zeta\ndescription: Use when tuning.\ntopics: [fleet]\n---\n\n# zeta\n")
    _refresh(skills_vault)
    whole = _activate(skills_vault)["skills"]
    _one_item_bound(skills_vault, whole["items"])
    caller = context_views.CallerView.current(skills_vault)

    block = skills_context.compile_block(skills_vault, caller, domains=["fleet"], reached=[MID])

    assert _names(block) == ["alpha"] and block["omitted"] == 2
    assert _turn(block) == ["zeta", "mid"]


def test_an_overflowing_catalogue_is_held_once_while_the_turns_domains_change(domain_vault):
    """The listing reads no turn, so a held catalogue stays unchanged and is not pointed at again; the turn's items still move."""
    _topic_skill(domain_vault, "alpha-pantry", "cooking")
    _topic_skill(domain_vault, "zulu-lantern", "games")
    _listed(domain_vault, GAMES_TURN, [("skill", "alpha-pantry"), ("skill", "zulu-lantern")], ["games", "media"])

    first = _activate_profiles(domain_vault, GAMES_TURN)
    second = _activate_profiles(domain_vault, GENERAL_TURN, continuity=first["continuity"])
    third = _activate_profiles(domain_vault, GAMES_TURN, continuity=second["continuity"])

    assert first["skills"]["state"] == "ready" and first["next_action"]["state"] == "skill_check"
    for later in (second, third):
        assert later["skills"]["state"] == "unchanged" and later["skills"]["items"] == []
        assert (later.get("next_action") or {}).get("state") != "skill_check"
    assert _turn(second["skills"]) == [] and _turn(third["skills"]) == ["zulu-lantern"]


# --------------------------------------------------------------------------- #
# A catalogue that overflows still names every item it had no room to list
# --------------------------------------------------------------------------- #


def _named(block: dict) -> list[tuple[str, str]]:
    return [(kind, name) for kind, names in (block.get("names") or {}).items() for name in names]


def test_an_overflowing_catalogue_names_a_collection_that_shares_no_word_or_domain_with_the_turn(skills_vault):
    """The agent sees the collection and decides: no topic, domain or shared word is needed to offer it."""
    _collection(skills_vault, "Pantry", "Pantry counts", "Counts of jars kept on each shelf.")
    _refresh(skills_vault)
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    _one_item_bound(skills_vault, whole["items"], names_chars=2000)

    block = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]

    assert _names(block) == ["alpha"]
    assert _named(block) == [("skill", "mid"), ("skill", "zeta"), ("collection", "Pantry counts")]
    assert block["omitted"] == 0
    assert "collection='<name>'" in block["names_advice"]


def test_names_past_their_bound_are_counted_as_omitted(skills_vault):
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    _one_item_bound(skills_vault, whole["items"], names_chars=len(vault_skills.names_text({"skill": ["mid"]})))

    block = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]

    assert _named(block) == [("skill", "mid")] and block["omitted"] == 1


def test_a_held_overflowing_catalogue_repeats_no_names(skills_vault):
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    _one_item_bound(skills_vault, whole["items"], names_chars=2000)
    first = _activate(skills_vault, turn=NO_SKILL_NAMED)

    later = _activate(skills_vault, turn=NO_SKILL_NAMED, continuity=first["continuity"])["skills"]

    assert _named(first["skills"]) and later["state"] == "unchanged" and "names" not in later


def test_a_collection_the_caller_cannot_see_is_never_named(skills_vault):
    hidden = _collection(skills_vault, "Depot Stock", "Depot stock", DEPOT_BODY)
    _withhold(skills_vault, hidden, ceiling=0)
    _refresh(skills_vault)
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED, caller=_external())["skills"]
    _one_item_bound(skills_vault, whole["items"], names_chars=2000)

    block = _activate(skills_vault, turn=NO_SKILL_NAMED, caller=_external())["skills"]

    assert "Depot stock" not in [name for _, name in _named(block)] + _names(block)


def test_names_fill_their_bound_exactly_across_both_kinds(skills_vault):
    """The bound counts the grouped text the hook writes, so names that exactly fill it are all served."""
    _collection(skills_vault, "Pantry", "Pantry counts", "Counts of jars kept on each shelf.")
    _refresh(skills_vault)
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    exact = len(vault_skills.names_text({"skill": ["mid", "zeta"], "collection": ["Pantry counts"]}))

    _one_item_bound(skills_vault, whole["items"], names_chars=exact)
    filled = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    _one_item_bound(skills_vault, whole["items"], names_chars=exact - 1)
    short = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]

    assert filled["names"] == {"skill": ["mid", "zeta"], "collection": ["Pantry counts"]} and filled["omitted"] == 0
    assert short["names"] == {"skill": ["mid", "zeta"]} and short["omitted"] == 1


# --------------------------------------------------------------------------- #
# The served-context record keeps which catalogue each response carried, by reference
# --------------------------------------------------------------------------- #


def _catalogue_rows(root: Path) -> list[tuple[str | None, list[str]]]:
    """Each retained row's recorded `(skills_generation, skills_turn_refs)`, oldest first."""
    with closing(sqlite3.connect(served_context.sidecar_path(root))) as connection:
        return [
            (generation, json.loads(refs)) for generation, refs in
            connection.execute("SELECT skills_generation, skills_turn_refs FROM served_context ORDER BY timestamp, rowid")
        ]


def _offered(root: Path) -> dict[str, list[str]]:
    """The recorded offers: each generation's offered skill references."""
    with closing(sqlite3.connect(served_context.sidecar_path(root))) as connection:
        return {generation: json.loads(refs) for generation, refs in connection.execute("SELECT generation, refs FROM catalogue_offers")}


def test_a_name_only_skill_is_recorded_as_offered_once_per_generation_and_a_collection_is_left_out(skills_vault):
    _collection(skills_vault, "Pantry", "Pantry counts", "Counts of jars kept on each shelf.")
    _refresh(skills_vault)
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    _one_item_bound(skills_vault, whole["items"], names_chars=2000)

    first = _activate(skills_vault, turn=NO_SKILL_NAMED)
    second = _activate(skills_vault, turn=NO_SKILL_NAMED, continuity=first["continuity"])

    generation = first["skills"]["generation"]
    assert _named(first["skills"]) == [("skill", "mid"), ("skill", "zeta"), ("collection", "Pantry counts")]
    assert second["skills"]["state"] == "unchanged"
    # alpha is listed, mid and zeta are named without a line, and the collection is no skill.
    assert _offered(skills_vault)[generation] == [ALPHA, MID, ZETA]
    assert [rows[0] for rows in _catalogue_rows(skills_vault)][-2:] == [generation, generation]


def test_an_unchanged_response_records_its_generation_and_turn_skills_and_no_second_copy_of_the_offers(skills_vault):
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    _one_item_bound(skills_vault, whole["items"])
    first = _activate(skills_vault, turn=NO_SKILL_NAMED)

    second = _activate(skills_vault, turn=NO_SKILL_NAMED, continuity=first["continuity"])

    generation = first["skills"]["generation"]
    assert second["skills"]["state"] == "unchanged" and _turn(second["skills"]) == ["zeta"]
    # zeta is chosen for the turn but is no offer of the catalogue, which lists alpha alone.
    assert _catalogue_rows(skills_vault)[-1] == (generation, [ZETA])
    assert _offered(skills_vault)[generation] == [ALPHA]


def test_the_owner_readout_resolves_and_counts_the_skills_a_response_chose_for_its_turn(skills_vault):
    whole = _activate(skills_vault, turn=NO_SKILL_NAMED)["skills"]
    _one_item_bound(skills_vault, whole["items"])
    first = _activate(skills_vault, turn=NO_SKILL_NAMED)
    second = _activate(skills_vault, turn=NO_SKILL_NAMED, continuity=first["continuity"])
    assert _turn(second["skills"]) == ["zeta"]

    receipt = served_context.read(skills_vault, served_context_id=second["served_context_id"])
    occurrences = served_context.read(skills_vault)["ref_occurrences"]
    with closing(sqlite3.connect(served_context.sidecar_path(skills_vault))) as connection, connection:
        connection.execute("UPDATE served_context SET skills_turn_refs = '[]' WHERE id = ?", (second["served_context_id"],))

    assert {"ref": ZETA, "state": "resolved", "path": ZETA} in receipt["current_resolution"]
    assert served_context.read(skills_vault)["ref_occurrences"] == occurrences - 1


def test_an_unchanged_response_fills_an_offers_row_that_was_never_written(skills_vault):
    first = _activate(skills_vault)
    with closing(sqlite3.connect(served_context.sidecar_path(skills_vault))) as connection, connection:
        connection.execute("DELETE FROM catalogue_offers")

    second = _activate(skills_vault, continuity=first["continuity"])

    assert second["skills"]["state"] == "unchanged"
    assert _offered(skills_vault) == {first["skills"]["generation"]: [ALPHA, MID, ZETA]}


def test_a_catalogue_skill_read_after_a_recall_shows_as_opened_in_the_owner_readout(skills_vault, tmp_path, monkeypatch):
    """The readout of a default install: a recall offers the catalogue, `read_memory` opens one skill, the owner sees it."""
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(query_log, "_disabled", lambda: False)  # the suite turns local logging off
    _activate(skills_vault)

    _read(skills_vault, ZETA)

    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "served_context")
    with principal.request_scope(principal.owner_principal(surface="library")):
        catalogue = invoke_command(command, skills_vault)["method_use"]["catalogue"]
    skills = {entry["path"]: entry for entry in catalogue["skills"]}
    assert catalogue["offers_unrecorded"] == 0
    assert skills[ZETA]["offered"] == 1 and skills[ZETA]["opened"] == {"state": "observed", "count": 1}
    assert skills[ALPHA]["opened"]["count"] == 0


OTHER = f"{KB}/Notes/Restricted/other.md"


@pytest.fixture
def governed_skills_vault(skills_vault):
    """A vault whose policy withholds one skill from an external caller, so the owner's listing is decided page by
    page and its verdicts can be held, and a deletion of that skill is a governed one that writes a tombstone."""
    _withhold(skills_vault, OTHER, MID, ceiling=0)
    _reset_caches()
    skills_context._HELD.clear()
    return skills_vault


def _listing(root: Path, caller=None) -> tuple[dict, dict[str, int]]:
    """The skills block of one activation, and how many units its release decided live and served held."""
    handle = call_spans.MCP_CALL_TOKEN.set("held-verdicts")
    try:
        block = _activate(root, caller)["skills"]
    finally:
        call_spans.MCP_CALL_TOKEN.reset(handle)
    spans = {span["name"]: span.get("fields", {}).get("units", 0) for span in call_spans.pop_call_spans("held-verdicts")}
    return block, {"held": spans.get("recall.working_set.skills_held", 0), "live": spans.get("recall.working_set.skills_live", 0)}


def test_the_owners_second_listing_serves_every_skill_from_its_kept_verdicts_and_is_the_same_block(governed_skills_vault):
    first, first_units = _listing(governed_skills_vault)
    second, second_units = _listing(governed_skills_vault)

    assert first_units == {"held": 0, "live": 3}
    assert second_units == {"held": 3, "live": 0}
    assert second == first


def test_a_tombstone_after_a_held_verdict_drops_the_skill_without_a_catalogue_refresh(governed_skills_vault):
    """A held verdict is permissive; it must never outlive the tombstone that withholds the page."""
    root = governed_skills_vault
    first, _ = _listing(root)
    assert _names(first) == ["alpha", "mid", "zeta"]

    lifecycle.begin_deletion(root, source_rel=MID, trash_rel=f"{KB}/_trash/mid.md")
    after, units = _listing(root)

    assert _names(after) == ["alpha", "zeta"]
    assert units["held"] == 0 and units["live"] == 3


def test_an_edited_skill_page_is_decided_live_and_the_others_stay_held(governed_skills_vault):
    root = governed_skills_vault
    _listing(root)

    _skill(root, MID, "mid", "Use when planning a passage.", "Other steps, a different size.\n")
    edited, units = _listing(root)
    again, again_units = _listing(root)

    assert _names(edited) == ["alpha", "mid", "zeta"]
    assert units == {"held": 2, "live": 1}
    assert again_units == {"held": 3, "live": 0}


def test_a_changed_policy_decides_every_skill_again(governed_skills_vault):
    root = governed_skills_vault
    _listing(root)

    _withhold(root, OTHER, MID, f"{KB}/Notes/Restricted/another.md", ceiling=0)
    _reset_caches()
    _, units = _listing(root)

    assert units == {"held": 0, "live": 3}


def test_a_restricted_caller_never_reuses_the_owners_held_verdicts(governed_skills_vault):
    root = governed_skills_vault
    owner, _ = _listing(root)
    _, owner_units = _listing(root)

    restricted, restricted_units = _listing(root, caller=_external())
    _, again_units = _listing(root, caller=_external())

    assert _names(owner) == ["alpha", "mid", "zeta"] and owner_units["held"] == 3
    assert _names(restricted) == ["alpha", "zeta"]
    assert restricted_units == again_units == {"held": 0, "live": 0}


def test_a_records_collection_is_decided_live_on_every_listing_and_the_skills_stay_held(governed_skills_vault):
    """A collection's verdict reads the store's rows beside its page, so it is never held."""
    root = governed_skills_vault
    _collection(root, "Depot Stock", "Depot stock", DEPOT_BODY)
    _refresh(root)
    _listing(root)

    block, units = _listing(root)

    assert _names(block) == ["alpha", "mid", "zeta", "Depot stock"]
    assert units == {"held": 3, "live": 1}


def test_a_skill_page_made_unreadable_after_a_held_verdict_is_dropped_on_that_listing_like_without_the_holder(governed_skills_vault):
    """The size and the mtime of an unreadable page do not move, so only a live read proves the held verdict still holds."""
    root = governed_skills_vault
    first, _ = _listing(root)
    _listing(root)
    page = root / MID
    page.chmod(0)
    try:
        block, units = _listing(root)
    finally:
        page.chmod(0o644)

    assert block["state"] == "ready" and _names(block) == ["alpha", "zeta"]
    assert block["generation"] != first["generation"]  # a caller holding the old generation is told, not answered "unchanged"
    assert units == {"held": 2, "live": 1}


def test_a_category_serves_its_skill_only_when_the_reader_can_open_it(skills_vault):
    """A category whose `skill` names no skill the reader sees is served as unresolved, never by that name."""
    before = commands.op_schema_memory(skills_vault, subject="categories", operation="inspect")
    entries = {
        "engine_tuning": {"description": "A setting for the engine", "attributes": {"skill": "zeta"}},
        "passage_plan": {"description": "A planned passage", "attributes": {"skill": "never-written"}},
    }
    commands.op_schema_memory(
        skills_vault, subject="categories", operation="save", proposal={"upsert": entries},
        expected_hash=before["content_hash"], why="link categories to skills",
    )
    _refresh(skills_vault)

    inspected = commands.op_schema_memory(skills_vault, subject="categories", operation="inspect")

    served = {row["key"]: row["attributes"] for row in inspected["entries"] if row["key"] in entries}
    assert served["engine_tuning"]["skill"] == "zeta"
    assert served["passage_plan"]["skill_state"] == "unresolved" and "skill" not in served["passage_plan"]
    assert "never-written" not in json.dumps(inspected["entries"])


@pytest.fixture
def cut_listing(monkeypatch):
    """The request's time runs out after the first unit of the listing was decided."""
    decide = skills_context.egress.classify_units

    def cut(root, units, **kwargs):
        verdicts = decide(root, units, **kwargs)
        budget = request_budget.current()
        if budget is None:
            return verdicts
        budget.deadline = 0.0
        return [verdict if index == 0 else skills_context.egress.UNIT_WITHHELD_SILENTLY for index, verdict in enumerate(verdicts)]

    monkeypatch.setattr(skills_context.egress, "classify_units", cut)

    def listed(root: Path, caller=None, known: str | None = None) -> tuple[dict, request_budget.RequestBudget]:
        budget = request_budget.RequestBudget(seconds=50)
        token = request_budget.set_current(budget)
        try:
            with principal.request_scope(caller or principal.owner_principal(surface="library")):
                view = context_views.CallerView.current(root)
                return skills_context.compile_block(root, view, known_generation=known), budget
        finally:
            request_budget.reset_current(token)

    return listed


def test_a_listing_that_the_deadline_cut_says_that_items_may_be_missing(skills_vault, cut_listing):
    block, budget = cut_listing(skills_vault)

    assert _names(block) == ["alpha"]
    assert block["state"] == "behind" and "items may be missing" in block["note"]
    assert "working_set.skills" in budget.truncated
    # A caller that already holds these very items is still told, and holds nothing of a cut listing.
    again, _ = cut_listing(skills_vault, known=block["generation"])
    assert again["state"] == "behind" and _names(again) == ["alpha"]
    assert working_set_runtime.held_session_generation(block) is None


def test_the_next_request_with_time_lists_every_item(skills_vault, cut_listing):
    cut_listing(skills_vault)

    whole = _activate(skills_vault)["skills"]
    assert whole["state"] == "ready" and _names(whole) == ["alpha", "mid", "zeta"]


def test_a_cut_listing_tells_a_restricted_caller_nothing_of_a_hidden_skill(skills_vault, cut_listing):
    _withhold(skills_vault, MID, ceiling=0)
    _refresh(skills_vault)
    hidden, _ = cut_listing(skills_vault, caller=_external())
    (skills_vault / MID).unlink()
    _refresh(skills_vault)
    absent, _ = cut_listing(skills_vault, caller=_external())

    assert hidden["state"] == "behind"
    assert hidden == absent


@pytest.fixture
def cut_through_the_connector(skills_vault, monkeypatch):
    """Ask through the connector. The time of a recall that is `cut` runs out once its listing decided one page, and the
    store then reads no page's scopes. The recall gets its time back for its terminal filter."""
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(skills_vault))
    shutil.copytree(FIXTURE_VAULT / KB / "_Schema", skills_vault / KB / "_Schema", dirs_exist_ok=True)
    mcp = _surface_server(monkeypatch)
    egress = skills_context.egress
    classify, scopes, asked = egress.classify_units, egress.deciding_scopes, request_budget.cut_at_deadline

    def ask(caller, *, cut: bool, detail: str = "full") -> dict:
        until: list[float] = []

        def decides_one_page(*args, **kwargs):
            if until:
                return None
            found = scopes(*args, **kwargs)
            until.append(request_budget.current().deadline)
            request_budget.current().deadline = 0.0
            return found

        def of_the_listing(root, units, **how):
            with monkeypatch.context() as patched:
                if "held" in how:
                    patched.setattr(egress, "deciding_scopes", decides_one_page)
                return classify(root, units, **how)

        def is_cut(stage: str) -> bool:
            answer = asked(stage)
            if until and stage == "working_set.skills":
                request_budget.current().deadline = until[0]
            return answer

        async def invoke():
            async with Client(mcp) as client:
                return await client.call_tool(*public_call("activate_context", {
                    "turn": TURN, "response_detail": detail, "max_chars": 20000}))

        with monkeypatch.context() as patched:
            patched.setattr(principal, "resolve_mcp_principal", lambda: caller)
            if cut:
                patched.setattr(egress, "classify_units", of_the_listing)
                patched.setattr(request_budget, "cut_at_deadline", is_cut)
            packet = recall_summary.expand(asyncio.run(invoke()).structured_content)
        assert bool(until) is cut
        return packet["skills"]

    return ask


def _signed_in():
    """The restricted caller, as the connector knows one that signed in."""
    return replace(_external(), issuer_family="mcp-oauth")


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_a_verdict_that_the_deadline_made_is_not_kept_for_the_next_recall(skills_vault, cut_through_the_connector, detail):
    _withhold(skills_vault, MID, ceiling=0)
    _refresh(skills_vault)
    for caller, visible in ((principal.owner_principal(surface="mcp"), ["alpha", "mid", "zeta"]), (_signed_in(), ["alpha", "zeta"])):
        cut = cut_through_the_connector(caller, cut=True, detail=detail)
        assert _names(cut) == ["alpha"]
        # The short form has the note and no field for the state.
        assert "items may be missing" in cut["note"] and cut.get("state", "behind") == "behind"

        whole = cut_through_the_connector(caller, cut=False, detail=detail)
        assert _names(whole) == visible and "note" not in whole


def test_a_cut_listing_through_the_connector_is_the_same_with_and_without_a_hidden_skill(
    skills_vault, cut_through_the_connector,
):
    _withhold(skills_vault, MID, ceiling=0)
    _refresh(skills_vault)
    hidden = cut_through_the_connector(_signed_in(), cut=True)
    (skills_vault / MID).unlink()
    _refresh(skills_vault)

    assert cut_through_the_connector(_signed_in(), cut=True) == hidden
    assert hidden["state"] == "behind"

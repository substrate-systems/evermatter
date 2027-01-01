"""Domain profiles: typed pages, parent domains and the block a turn receives.

The workflow under test is an owner's profile page reaching the agent for the turns that touch its domain,
with no word or domain list in code. Each check names what only a real vault catches: a write that would let a
two-domain page serve twice, an unresolved topic that would widen a profile into a global one, a cycle that
would loop the resolver, and a block that would spend the turn's allowance or leak a hidden page.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from conftest import initialize_vault_state_offline
from test_activation_log import activation_log as activation_log
from test_activation_related_pages import (
    AXIS,
    FINGERPRINT,
    _passages,
    _planted_vault,
    _random_unit,
    _toward_turn,
)
from test_connector_boundary import SCOPE
from test_connector_boundary import configured_boundary as configured_boundary
from test_context_catalogue import _built, _page, _write
from test_episode_nudge import _as_mcp_caller
from test_governance_egress import _external, _gov_dir, _reset_caches
from test_private_vocabulary_instances import private_instances as private_instances
from test_working_set_withheld_twins import _withhold

from evermatter import (
    activation_conventions,
    capture_sweep,
    commands,
    context_catalogue,
    context_views,
    domain_profile_selection,
    domain_profiles,
    dreamer,
    embedding_backend,
    embeddings,
    episode_nudge,
    epistemic_graph,
    find,
    lexstore,
    note_types,
    ranking_config,
    readiness,
    recall_policy,
    recall_space,
    recall_summary,
    request_budget,
    semantic_language_registry,
    served_context,
    source_taxonomy,
    stance,
    unit_corrections,
    working_set_index,
    working_set_runtime,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.cli_ops import OpError
from evermatter.collection_store import ownership
from evermatter.governance import egress, principal
from evermatter.writer_lease import invoke_command

KB = "Knowledge Base"
PROFILES = f"{KB}/Notes/Profiles"
CONTENT = "- [rule] Prefer finished stories over endless series. ^story\n"


def _remember_profile(vault: Path, title: str, topics: list[str] | None, **options: object) -> dict:
    """Preview the profile and, unless the caller wants only the preview, commit with that preview's hash."""
    page = {"content": CONTENT, "title": title, "note_type": "profile", "status": "draft", "topics": topics}
    preview = commands.op_remember(vault, **page, **{**options, "validate_only": True})
    if options.get("validate_only"):
        return preview
    reviewed = {"draft_id": preview["draft_id"], "draft_hash": preview["draft_hash"], "draft_token": preview["draft_token"]}
    return commands.op_remember(vault, **page, **options, **reviewed)


def _save_domains(vault: Path, proposal: dict) -> dict:
    before = commands.op_schema_memory(vault, subject="domains", operation="inspect")
    return commands.op_schema_memory(
        vault, subject="domains", operation="save", proposal=proposal,
        expected_hash=before["content_hash"], why="organise the domains",
    )


@pytest.mark.usefixtures("owner_scope")
def test_the_typed_writer_files_a_global_and_a_domain_profile_in_one_area(vault: Path) -> None:
    saved = {
        "global": _remember_profile(vault, "Global profile", None),
        "travel": _remember_profile(vault, "Travel profile", ["travel"]),
    }

    assert {name: Path(result["path"]).parent.as_posix() for name, result in saved.items()} == {
        "global": f"{KB}/Notes/Profiles", "travel": f"{KB}/Notes/Profiles",
    }
    assert note_types.shipped_registry().types["profile"].partition == "none"


@pytest.mark.usefixtures("owner_scope")
def test_a_profile_covering_two_domains_is_refused_the_same_way_at_preview_and_commit(vault: Path) -> None:
    preview = _remember_profile(vault, "Two domains", ["travel", "health"], validate_only=True)
    with pytest.raises(ValueError, match="SEMANTIC_CONTRACT_BLOCKED") as commit:
        _remember_profile(vault, "Two domains", ["travel", "health"])

    (finding,) = preview["contract_result"]["blocking_findings"]
    assert finding["code"] == "INVALID_PROFILE_TOPICS" and "travel, health" in finding["detail"]
    assert finding["detail"] in str(commit.value) and finding["remediation"] in str(commit.value)
    assert not (vault / KB / "Notes" / "Profiles").exists()


@pytest.mark.usefixtures("owner_scope")
def test_a_parent_must_name_a_registered_domain_and_never_return_to_its_child(vault: Path) -> None:
    assert _save_domains(vault, {"upsert": {"field-survey": {"label": "Field survey", "parent": "travel"}}})["saved"]
    unknown = _save_domains(vault, {"upsert": {"field-survey": {"parent": "no-such-domain"}}})
    cycle = _save_domains(vault, {"upsert": {"travel": {"parent": "field-survey"}}})

    for refused in (unknown, cycle):
        assert refused["valid"] is False and refused["saved"] is None
    (named,) = (finding["detail"] for finding in unknown["findings"])
    assert "'field-survey'" in named and "'no-such-domain'" in named and "remove the parent" in named
    (looped,) = (finding["detail"] for finding in cycle["findings"])
    assert "'field-survey'" in looped and "'travel'" in looped and "cycle" in looped
    taxonomy = source_taxonomy.load_taxonomy(vault)
    assert taxonomy.domain_ancestors("field-survey") == ("travel",) and taxonomy.domains["travel"].parent is None


@pytest.mark.usefixtures("owner_scope")
def test_ancestors_come_nearest_first(vault: Path) -> None:
    _save_domains(vault, {"upsert": {
        "audio": {"label": "Audio", "parent": "media"}, "mixing": {"label": "Mixing", "parent": "audio"},
    }})

    assert source_taxonomy.load_taxonomy(vault).domain_ancestors("mixing") == ("audio", "media")


@pytest.mark.usefixtures("owner_scope")
def test_an_unregistered_topic_is_reported_without_blocking_the_write(vault: Path) -> None:
    preview = _remember_profile(vault, "Silent cinema", ["silent-cinema"], validate_only=True)

    (finding,) = preview["contract_result"]["warnings"]
    assert finding["code"] == "UNRESOLVED_PROFILE_TOPIC" and "silent-cinema" in finding["detail"]
    assert not preview["contract_result"]["blocking_findings"]


# --------------------------------------------------------------------------- #
# What a turn receives
# --------------------------------------------------------------------------- #

TAXONOMY = (
    "schema_version: 1\n"
    "domains:\n"
    "  media: {label: Media}\n"
    "  games: {label: Games, parent: media}\n"
    "  music: {label: Music, parent: media}\n"
    "  cooking: {label: Cooking}\n"
)
# Each profile speaks its own words, so a turn about one domain retrieves that domain's page alone.
RULE = {
    "global": "Keep a source for each claim.",
    "media": "Finished stories beat endless series.",
    "games": "Tactical cooperative play only, never twitch shooters.",
    "music": "Analogue warm albums only, never loudness masters.",
    "cooking": "Slow braises only, never deep frying.",
}
GAMES_TURN = "Which tactical cooperative games suit tonight"
BOTH_TURN = "Pick analogue warm albums and tactical cooperative games"
THREE_TURN = "Pick analogue warm albums, tactical cooperative games and slow braises"
GENERAL_TURN = "What is the boiling point of water at altitude"
# Names no word that any profile page holds, so only a reading of its meaning can reach the games profile.
PARAPHRASE_TURN = "Something fun for the table tonight with friends"
# Five short pages score a matching word far below the shipped keyword floor, so a test vault sets its own.
SMALL_VAULT_LIMITS = {"profile_lexical_floor": 1.0}
#: How a reply names all of this vault's profiles that it did not send.
OTHERS = f"{domain_profiles.OTHERS}Cooking, Games, Media, Music"
#: The shipped encoder's own floor.
FLOOR = embedding_backend.may_concern(embeddings.activation_model_name())[0]


def _profile(root: Path, name: str, topics: list[str] | None, text: str, extra: str = "") -> str:
    declared = "" if topics is None else f"topics: [{', '.join(topics)}]\n"
    return _write(
        root, f"{PROFILES}/{name}.md",
        f"---\ntype: profile\nstatus: active\n{declared}{extra}---\n\n# {name}\n\n{text}",
    )


def _rule(name: str, text: str | None = None) -> str:
    return f"- [rule] {text or RULE[name]} ^{name}\n"


def _refresh(root: Path) -> None:
    _reset_caches()
    lexstore.ensure_fresh(root)
    _built(root).close()
    working_set_runtime.reset_caches_for_tests()


def _set_budgets(root: Path, **budgets: float) -> None:
    path = activation_conventions.override_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"schema_version": 1, "budgets": {**SMALL_VAULT_LIMITS, **budgets}}), encoding="utf-8")
    activation_conventions.clear_cache()


def _seed_profiles(root: Path) -> None:
    """The domain registry, the schema the profile type needs, one global profile and one per domain."""
    _write(root, f"{KB}/_Schema/source-taxonomy.yaml", TAXONOMY)
    _write(root, f"{KB}/_Schema/SKILL.md", "# Memory schema\n")
    schema = Path(stance.__file__).parent / "_scaffold/_Schema/references"
    for name in ("page-types.md",):
        _write(root, f"{KB}/_Schema/references/{name}", (schema / name).read_text(encoding="utf-8"))
    _profile(root, "global", None, _rule("global"))
    for domain in ("media", "games", "music", "cooking"):
        _profile(root, domain, [domain], _rule(domain))


@pytest.fixture(autouse=True)
def _roomy_replacement_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # These tests check which profile a turn selects, not how fast: under parallel CI load the replacement
    # coverage overran its 0.1 s deadline (`budget_exhausted`) and the block came back "unavailable".
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)


@pytest.fixture
def profiles_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed_profiles(tmp_path)
    _set_budgets(tmp_path)
    initialize_vault_state_offline(tmp_path, source="domain profiles fixture")
    _refresh(tmp_path)
    with principal.library_scope():
        yield tmp_path


def _encoder_present(monkeypatch) -> None:
    """A resident activation encoder that maps every turn to the same unit vector, `AXIS`; passages are random."""
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "embed_activation_passages", _passages)
    monkeypatch.setattr(embeddings, "embed_activation_passages_if_loaded", _passages)
    monkeypatch.setattr(embeddings, "activation_fingerprint", lambda: FINGERPRINT)
    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", lambda text: AXIS)
    monkeypatch.setattr(readiness, "should_defer", lambda component: False)
    monkeypatch.setattr(recall_space, "resident_fingerprint", lambda model: FINGERPRINT)


def _plant_profile_chunks(root: Path, near: dict[str, float] | None = None) -> int:
    """One recall chunk per profile page, the `near` pages' at their cosine to the turn vector, and every index built.

    `near` maps a domain to the cosine its page's chunk gets; it defaults to the games page at 0.8. The other pages'
    chunks are random, far from the turn. Returns the number of anchors that carry a vector, which decides whether the
    turn slice encodes the turn.
    """
    _reset_caches()
    near = {"games": 0.8} if near is None else near
    recall = embeddings.get_embedding_index(root)
    for domain in dict.fromkeys(("global", "media", "games", "music", "cooking", *near)):
        rel = f"{PROFILES}/{domain}.md"
        chunk = _toward_turn(near[domain]) if domain in near else _random_unit(rel)
        recall.upsert_file(rel, ["profile chunk"], chunk[None, :], 1.0)
    recall.all_vectors()
    lexstore.ensure_fresh(root)
    index = working_set_index.WorkingSetIndex(root)
    index.rebuild()
    anchors = len(index.vector_matrix(FINGERPRINT)[0])
    index.close()
    _built(root).close()
    working_set_runtime.reset_caches_for_tests()
    return anchors


@pytest.fixture
def semantic_vault(vault, monkeypatch):
    """Fifty background anchors, enough for the turn slice to encode, and a games page chunk near the turn's vector.

    The turn vector is planted (a real encoder is out of the loop); the vault, the catalogue, the recall matrix,
    the lexical index, the anchor lane and egress are real. The vault keeps the shipped selection limits.
    """
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _planted_vault(vault, monkeypatch, {})
    _seed_profiles(vault)
    assert _plant_profile_chunks(vault) >= ranking_config.DEFAULT_RANKING.working_set_semantic_min_population
    with principal.library_scope():
        yield vault


@pytest.fixture
def small_semantic_vault(tmp_path, monkeypatch):
    """The same planted encoder over a catalogue under the slice's anchor minimum, so the slice encodes nothing."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(tmp_path))
    embeddings.clear_embedding_indexes()
    _encoder_present(monkeypatch)
    _seed_profiles(tmp_path)
    initialize_vault_state_offline(tmp_path, source="domain profiles small vault fixture")
    anchors = _plant_profile_chunks(tmp_path)
    assert 0 < anchors < ranking_config.DEFAULT_RANKING.working_set_semantic_min_population
    with principal.library_scope():
        yield tmp_path


def _activate(root: Path, turn: str, *, who=None, **arguments) -> dict:
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "activate_context")
    arguments.setdefault("max_chars", 2000)
    with principal.request_scope(who or principal.owner_principal(surface="library")):
        return invoke_command(command, root, turn=turn, **arguments)


def _served(packet: dict) -> dict[str, list[str]]:
    """Each served domain's line texts, in served order."""
    return {entry["domain"]: [line["text"] for line in entry["lines"]] for entry in packet["domain_profiles"]["profiles"]}


def _basis(packet: dict) -> dict[str, dict]:
    """Each served or omitted profile's `basis`, by domain."""
    block = packet["domain_profiles"]
    return {entry["domain"]: entry["basis"] for entry in (*block["profiles"], *block["omitted"])}


def _cost(packet: dict, *domains: str) -> int:
    """What the named domains' lines occupy in the block's budget: as the hook renders them, without the page."""
    return sum(
        domain_profiles._printed_chars(entry["label"], line) + 1
        for entry in packet["domain_profiles"]["profiles"] if entry["domain"] in domains for line in entry["lines"]
    )


def test_a_gaming_turn_serves_games_then_its_ancestor_and_no_music(profiles_vault) -> None:
    packet = _activate(profiles_vault, GAMES_TURN)

    assert packet["domain_profiles"]["state"] == "ready" and packet["domain_profiles"]["omitted"] == []
    assert _served(packet) == {"games": [RULE["games"]], "media": [RULE["media"]]}
    assert list(_served(packet)) == ["games", "media"]
    # No turn vector exists in this vault (too few anchors to calibrate one), and the block says it read words only.
    assert packet["domain_profiles"]["selection"] == "lexical"


def test_each_served_profile_names_the_route_that_put_it_in_the_block_and_the_compact_reply_keeps_it(profiles_vault) -> None:
    """Defect: a profile appeared with no reason, so neither the agent nor the person could tell why it was there."""
    packet = _activate(profiles_vault, GAMES_TURN)

    games, media = _basis(packet)["games"], _basis(packet)["media"]
    assert media == {"route": "ancestor", "of": "games"}
    assert (games["route"], games["floor"]) == ("lexical", SMALL_VAULT_LIMITS["profile_lexical_floor"])
    assert games["score"] >= games["floor"] and games["score"] == round(games["score"], 3)
    compact = recall_summary.project(packet)["domain_profiles"]
    assert {entry["domain"]: entry["basis"] for entry in compact["profiles"]} == _basis(packet)


def test_two_touched_domains_serve_their_shared_ancestor_once(profiles_vault) -> None:
    packet = _activate(profiles_vault, BOTH_TURN)

    domains = [entry["domain"] for entry in packet["domain_profiles"]["profiles"]]
    assert sorted(domains) == ["games", "media", "music"]
    assert domains[-1] != "games" and domains.count("media") == 1


def test_replacement_query_count_stays_fixed_across_profile_ancestors(profiles_vault, monkeypatch) -> None:
    domains = {}
    pages = []
    for index in range(12):
        domain = f"depth-{index}"
        domains[domain] = {"label": f"Depth {index}"}
        if index:
            domains[domain]["parent"] = f"depth-{index - 1}"
        path = _profile(profiles_vault, domain, [domain], _rule(domain, f"Calibration level {index}."))
        pages.append(domain_profiles.ProfilePage(path, path, domain))
    _write(profiles_vault, f"{KB}/_Schema/source-taxonomy.yaml", yaml.safe_dump({"schema_version": 1, "domains": domains}))
    _refresh(profiles_vault)
    taxonomy = source_taxonomy.load_taxonomy(profiles_vault)
    reading = domain_profiles.Reading(taxonomy, tuple(pages), ("depth-11",), domain_profile_selection.LEXICAL)
    assert len(reading.domains()) == 12

    statements = []
    open_snapshot = epistemic_graph.EpistemicGraphIndex._open_read_snapshot

    def trace_snapshot(index, **kwargs):
        connection = open_snapshot(index, **kwargs)
        if connection is not None:
            connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "_open_read_snapshot", trace_snapshot)
    with principal.request_scope(principal.owner_principal(surface="library")), principal.invocation_scope():
        caller = context_views.CallerView.current(profiles_vault)
        block = domain_profiles.compile_block(profiles_vault, caller, reading=reading)

    assert block["state"] == "ready"
    assert len([query for query in statements if "graph_edges" in query]) == 1


def test_a_general_turn_touches_no_profile(profiles_vault) -> None:
    packet = _activate(profiles_vault, GENERAL_TURN)

    assert packet["domain_profiles"] == {
        "state": "empty", "profiles": [], "omitted": [], "selection": "lexical", "others": OTHERS,
    }


def test_an_unresolved_topic_supplies_nothing_and_never_becomes_global(profiles_vault) -> None:
    _profile(profiles_vault, "silent", ["silent-cinema"], _rule("silent", "Silent features only, never talkies."))
    _refresh(profiles_vault)

    packet = _activate(profiles_vault, "Which silent features suit tonight")

    assert "silent" not in json.dumps(packet["domain_profiles"]) and "silent" not in json.dumps(packet["stance"])
    assert [item["text"] for item in packet["stance"]["items"]] == [RULE["global"]]


def test_a_vault_keeps_the_most_domains_its_limit_names_and_their_ancestors(profiles_vault) -> None:
    named = {"games", "music", "cooking"}
    _set_budgets(profiles_vault, profile_domains_max=2)
    two = set(_served(_activate(profiles_vault, THREE_TURN)))
    _set_budgets(profiles_vault, profile_domains_max=3)

    three = set(_served(_activate(profiles_vault, THREE_TURN)))

    assert len(named & two) == 2 and "media" in two
    assert named <= three and "media" in three


SOUNDTRACK_TURN = "I love the soundtrack of Lantern Hollow, the adventure game. What else should I listen to?"
#: The scores of `games` and `music` are what the shipped encoder gives this turn against two invented profiles; the
#: other two lie below. Without the words "the adventure game" the music profile gets `SOUNDTRACK_ALONE`.
SOUNDTRACK_SCORES = {"games": 0.492, "music": 0.470, "cooking": 0.35, "media": 0.1}
SOUNDTRACK_ALONE = 0.464


def _over_mcp(monkeypatch, **arguments) -> dict:
    """`recall_context` as a chat app calls it: no hook, and the connector's default reply."""
    from evermatter import server as server_module

    monkeypatch.setattr(server_module, "load_dotenv", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("EVERMATTER_DISABLE_FILE_WATCHER", "1")
    server = server_module.build_server(require_auth=False)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        payload = asyncio.run(server.call_tool("recall_context", arguments, run_middleware=False)).structured_content
    return payload["result"] if set(payload) == {"result"} else payload


def test_a_question_between_two_subjects_brings_both_profiles_whole_on_the_default_reply(semantic_vault, monkeypatch) -> None:
    """Defects: the music profile lay under the floor, and a served profile was cut to a few lines because each line spent
    much of a small budget on its own reference."""
    aims = [f"Hear record {number} whole, on the good speakers, before you judge what it does with silence" for number in range(40)]
    _profile(semantic_vault, "music", ["music"], _rule("music") + "".join(
        f"- [{'goal' if number % 2 else 'preference'}] {aim} ^aim{number}\n" for number, aim in enumerate(aims)
    ))
    _refresh(semantic_vault)
    _plant_profile_chunks(semantic_vault, SOUNDTRACK_SCORES)
    assert SOUNDTRACK_ALONE >= embedding_backend.may_concern("BAAI/bge-m3")[0]

    first = _over_mcp(monkeypatch, turn=SOUNDTRACK_TURN)

    block = first["domain_profiles"]
    entries = {entry["domain"]: entry for entry in block["profiles"]}
    assert {"games", "music"} <= set(entries), block
    [music] = entries["music"]["lines"]
    assert music["ref"] and [line.partition("] ")[::2] for line in music["lines"][1:]] == [
        (f"[{'goal' if number % 2 else 'preference'}", aim) for number, aim in enumerate(aims)
    ]
    assert json.dumps(entries["music"]).count(music["ref"]) == 1
    assert block["others"] == f"{domain_profiles.OTHERS}Cooking" and RULE["cooking"] not in json.dumps(first)

    again = _over_mcp(monkeypatch, turn=SOUNDTRACK_TURN, continuity=first["continuity"])
    # The rest of the reply may quote the page; the block sends nothing twice.
    held = again.get("domain_profiles") or {}
    assert not any(entry.get("lines") for entry in held.get("profiles") or ()) and "others" not in held, held


CROWD = ("sailing", "gardening", "pottery", "archery", "astronomy", "beekeeping", "calligraphy")


def _crowd(root: Path) -> list[str]:
    """Seven more profiles beside the four, each of a domain of its own."""
    _write(root, f"{KB}/_Schema/source-taxonomy.yaml", TAXONOMY + "".join(f"  {name}: {{label: {name.title()}}}\n" for name in CROWD))
    for name in CROWD:
        _profile(root, name, [name], f"- [goal] One whole year of {name}. ^{name}\n")
    return ["media", "games", "music", "cooking", *CROWD]


def test_a_turn_near_to_every_profile_selects_none_and_one_that_stands_out_brings_all_that_fit(semantic_vault) -> None:
    """Defect: a follow-up that points to no subject scored above the floor against every profile, and eight came whole."""
    domains = _crowd(semantic_vault)
    _plant_profile_chunks(semantic_vault, {domain: 0.55 + place / 1000 for place, domain in enumerate(domains)})
    follow_up = _activate(semantic_vault, "Make it shorter and drop the last paragraph")["domain_profiles"]

    _plant_profile_chunks(semantic_vault, {domain: 0.55 for domain in domains} | {"pottery": 0.8})
    about_one = _served(_activate(semantic_vault, "Which glaze suits this bowl"))

    assert follow_up["profiles"] == [] and follow_up["selection"] == "semantic"
    # No count of domains keeps one out.
    assert list(about_one)[0] == "pottery" and set(about_one) == set(domains)


def test_the_profiles_that_did_not_come_are_named_once_and_a_name_opens_its_profile(profiles_vault, monkeypatch) -> None:
    """Defect: a person's profile that the selection missed left no trace, so the agent could not ask for it."""
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(profiles_vault))
    _set_budgets(profiles_vault, profile_lexical_floor=100)

    first = _over_mcp(monkeypatch, turn=GENERAL_TURN)
    later = _over_mcp(monkeypatch, turn=THREE_TURN, continuity=first["continuity"])
    opened = _over_mcp(monkeypatch, turn="games", continuity=later["continuity"])

    assert first["domain_profiles"]["others"] == OTHERS and not first["domain_profiles"].get("profiles")
    assert "domain_profiles" not in later
    entries = {entry["domain"]: entry for entry in opened["domain_profiles"]["profiles"]}
    assert entries["games"]["basis"] == {"route": "named"} and RULE["games"] in json.dumps(entries["games"])
    assert "others" not in opened["domain_profiles"]
    # The hook of a coding agent prints the same line, also when no profile came.
    shown = hook._format_domain_profiles_block(_activate(profiles_vault, GENERAL_TURN)["domain_profiles"])
    assert shown == f"- profiles: {OTHERS}"


def test_names_past_the_guard_are_counted_with_the_call_that_lists_them(profiles_vault, monkeypatch) -> None:
    """Catches a guard against a runaway reply that drops names without a word, or that points at a call which lacks them."""
    monkeypatch.setattr(domain_profiles, "OTHERS_MAX_CHARS", len("Cooking, Games, "))
    _set_budgets(profiles_vault, profile_lexical_floor=100)

    others = _activate(profiles_vault, GENERAL_TURN)["domain_profiles"]["others"]
    found = find.find(profiles_vault, query="", types=["profile"], limit=100)

    assert others == f"{domain_profiles.OTHERS}Cooking, Games{domain_profiles.OTHERS_MORE.format(count=2)}"
    assert {"media", "music"} <= {hit.title for hit in found}


@pytest.mark.parametrize("known_by", ["its own project", "the project registry", "a topic carrier"])
def test_a_clients_profile_comes_only_by_its_name_or_for_its_project(profiles_vault, known_by) -> None:
    """Defect: a client's profile could come into an unrelated conversation as one that may fit."""
    _write(profiles_vault, f"{KB}/_Schema/project-keys.yaml", (
        "projects:\n  harbour:\n    path: Projects/Harbour\n    tenant_scoped: true\n"
        # Music belongs to the owner's own project too, so it is no client's.
        f"    domain: [{'cooking, ' if known_by == 'the project registry' else ''}music]\n"
        "  pantry:\n    path: Projects/Pantry\n    domain: music\n"
    ))
    if known_by == "a topic carrier":
        _write(profiles_vault, f"{KB}/_Schema/topic-carriers.yaml", (
            "schema_version: 1\nentries:\n  harbour-work:\n    description: The client's work.\n"
            "    attributes: {kind: project, match: harbour, topics: [cooking], origin: {cooking: inferred}}\n"
        ))
    own = "project: harbour\n" if known_by == "its own project" else ""
    _profile(profiles_vault, "cooking", ["cooking"], _rule("cooking"), own)
    _profile(profiles_vault, "music", ["music"], _rule("music"), "project: pantry\n")
    _refresh(profiles_vault)
    turn = "Pick analogue warm albums and slow braises"

    elsewhere = _activate(profiles_vault, turn)["domain_profiles"]
    for_it = _activate(profiles_vault, turn, workspace="harbour")
    by_name = _activate(profiles_vault, f"{turn} for the cooking client")

    assert [entry["domain"] for entry in elsewhere["profiles"]] == ["music", "media"]
    assert "cooking" not in json.dumps(elsewhere).lower()
    assert "cooking" in _served(for_it) and "cooking" in _served(by_name)


def test_over_the_ceiling_the_longest_lines_are_cut_and_the_newest_line_stays(profiles_vault) -> None:
    newest = "Ask before you start a second campaign"
    _profile(profiles_vault, "games", ["games"], _rule("games") + "".join(
        f"- [goal] Campaign {number} {'goes on with the same crew ' * 60}to the end ^c{number}\n" for number in range(2)
    ) + f"- [preference] {newest} ^newest\n")
    _refresh(profiles_vault)
    _set_budgets(profiles_vault, domain_profile_max_chars=1500)

    block = _activate(profiles_vault, GAMES_TURN)["domain_profiles"]

    lines = next(entry["lines"] for entry in block["profiles"] if entry["domain"] == "games")
    assert [bool(line.get("shortened")) for line in lines] == [False, True, True, False]
    assert lines[0]["text"] == RULE["games"] and lines[-1]["text"] == newest
    assert all(line["text"].endswith("\u2026") for line in lines[1:3])
    assert sum(domain_profiles._printed_chars("Games", line) + 1 for line in lines) <= 1500
    assert domain_profiles.NOTE_CUT in block["note"]


def test_over_budget_keeps_the_strongest_and_lists_the_rest_to_read_on_demand(profiles_vault) -> None:
    roomy = _activate(profiles_vault, BOTH_TURN)
    served = [entry["domain"] for entry in roomy["domain_profiles"]["profiles"]]
    _set_budgets(profiles_vault, profiles_max_chars=_cost(roomy, *served[:2]))

    tight = _activate(profiles_vault, BOTH_TURN)

    assert list(_served(tight)) == served[:2]
    assert tight["domain_profiles"]["omitted"] == [{
        "domain": served[2], "label": served[2].title(), "ref": f"{PROFILES}/{served[2]}.md",
        "basis": {"route": "ancestor", "of": served[0]},
    }]


GOAL = "Finish one tactical campaign each season"


def _with_a_goal(root: Path) -> None:
    _profile(root, "games", ["games"], _rule("games") + f"- [goal] {GOAL} ^campaign\n")
    _refresh(root)


def test_a_goal_line_is_served_as_a_goal_with_the_meaning_of_goal(profiles_vault) -> None:
    _with_a_goal(profiles_vault)

    block = _activate(profiles_vault, GAMES_TURN)["domain_profiles"]

    goal = next(line for entry in block["profiles"] for line in entry["lines"] if line["text"].startswith(GOAL))
    assert goal["categories"] == ["goal"]
    # `rule` is a category no registry defines, so only `goal` has a meaning to serve.
    teach = semantic_language_registry.core_registry().core_categories["goal"].teach
    assert block["category_definitions"] == [{"category": "goal", "definition": teach}]
    assert block["definitions_omitted"] == 0
    rendered = hook._format_domain_profiles_block(block)
    assert f"[goal] {GOAL}" in rendered and f"- profile definitions: goal: {teach}" in rendered
    compact = recall_summary.project({"domain_profiles": block})["domain_profiles"]
    assert compact["category_definitions"] == block["category_definitions"]
    # The compact reply writes a line's kind before its text.
    assert f"[goal] {GOAL}" in json.dumps(compact["profiles"])


def test_profiles_serve_each_pages_meaning_when_the_same_key_names_different_rules(vault, private_instances):
    from evermatter.vocabulary import instances, registry_spec

    _seed_profiles(vault)
    private_path = _profile(vault, "games", ["games"], "- [pace] Short rounds. ^rounds\n", "project: private-project\n")
    public_path = _profile(vault, "media", ["media"], "- [pace, frequency] Choose a short series. ^series\n")
    with principal.request_scope(private_instances("full")), principal.invocation_scope():
        def define(scope, text):
            path = instances.select(vault, registry_spec("categories"), scope).overlay(vault)
            path.parent.mkdir(parents=True, exist_ok=True)
            categories = {
                "pace": {"description": text},
                "frequency": {"description": "Maintenance interval", "scope": {"page_types": ["insight"]}},
            }
            path.write_text(yaml.safe_dump({"schema_version": 1, "categories": categories}))

        define(None, "Episodes per week")
        define(SCOPE, "Minutes per turn")
        instances.select(vault, source_taxonomy.KIND_SPEC, None).overlay(vault).write_text(TAXONOMY)
        _refresh(vault)
        caller = context_views.CallerView.current(vault)
        reading = domain_profiles.Reading(
            source_taxonomy.load_taxonomy(vault),
            (
                domain_profiles.ProfilePage(private_path, private_path, "games"),
                domain_profiles.ProfilePage(public_path, public_path, "media"),
            ),
            ("games",), domain_profile_selection.LEXICAL,
        )
        block = domain_profiles.compile_block(vault, caller, reading=reading)
        assert len(block["profiles"]) == 2, block
        assert all(line["ref"].partition("#")[0] for entry in block["profiles"] for line in entry["lines"])
        page_of = {p["domain"]: p["lines"][0]["ref"].partition("#")[0] for p in block["profiles"]}
        assert {d["definition"]: d["refs"] for d in block["category_definitions"]} == {
            "Minutes per turn": [page_of["games"]], "Episodes per week": [page_of["media"]],
        }
        rendered = hook._format_domain_profiles_block(block)
        assert f"pace: Minutes per turn [{page_of['games']}]" in rendered
        known = {p["domain"]: p["generation"] for p in block["profiles"]}
        define(SCOPE, "Seconds per turn")
        refreshed = domain_profiles.compile_block(vault, caller, reading=reading, known_generations=known)
        assert [(d["definition"], d["refs"]) for d in refreshed["category_definitions"]] == [
            ("Seconds per turn", [page_of["games"]]),
        ]

    with principal.request_scope(private_instances("limited")), principal.invocation_scope():
        public = domain_profiles.compile_block(vault, context_views.CallerView.current(vault), reading=reading)
        assert [p["domain"] for p in public["profiles"]] == ["media"]
        assert public["category_definitions"] == [
            {"category": "pace", "definition": "Episodes per week", "refs": [page_of["media"]]},
        ]


def test_a_definition_that_does_not_fit_is_counted_and_never_pushes_out_a_line(profiles_vault, monkeypatch) -> None:
    # Long enough that a hook with room for these lines alone has room for the notice, which has its own.
    _profile(profiles_vault, "games", ["games"], (
        _rule("games") + f"- [goal] {GOAL} ^campaign\n- [rule] {'Play on with the same crew. ' * 12}^crew\n"
    ))
    _refresh(profiles_vault)
    roomy = _activate(profiles_vault, GAMES_TURN)
    served = [entry["domain"] for entry in roomy["domain_profiles"]["profiles"]]
    _set_budgets(profiles_vault, profiles_max_chars=_cost(roomy, *served))

    tight = _activate(profiles_vault, GAMES_TURN)["domain_profiles"]

    assert _served({"domain_profiles": tight}) == _served(roomy)
    assert tight["omitted"] == roomy["domain_profiles"]["omitted"]
    assert tight["category_definitions"] == []
    assert tight["definitions_omitted"] == 1
    # Give the hook exactly the room the served lines occupy, so the notice must survive a full block.
    monkeypatch.setattr(hook, "_PROFILES_MAX_CHARS", _cost(roomy, *served))
    rendered = hook._format_domain_profiles_block(tight)
    assert GOAL in rendered
    assert "1 category definition not shown" in rendered
    assert "schema.inspect" in rendered and "registry_scope" in rendered


def test_a_shared_ancestor_cannot_displace_a_directly_touched_profile(profiles_vault) -> None:
    roomy = _activate(profiles_vault, BOTH_TURN)
    direct = [domain for domain in _served(roomy) if domain != "media"]
    assert set(direct) == {"games", "music"}
    _set_budgets(profiles_vault, profiles_max_chars=_cost(roomy, *direct))

    tight = _activate(profiles_vault, BOTH_TURN)

    assert list(_served(tight)) == direct
    assert tight["domain_profiles"]["omitted"] == [{
        "domain": "media", "label": "Media", "ref": f"{PROFILES}/media.md",
        "basis": {"route": "ancestor", "of": direct[0]},
    }]


def test_a_restricted_reader_keeps_the_inherited_profile_order(profiles_vault) -> None:
    hidden = _page(profiles_vault, "hidden", body="- [rule] A withheld instruction. ^hidden\n")
    _withhold(profiles_vault, hidden, ceiling=0)
    _refresh(profiles_vault)
    roomy = _activate(profiles_vault, BOTH_TURN, who=_external())
    first, ancestor, second = _served(roomy)
    assert ancestor == "media" and {first, second} == {"games", "music"}
    _set_budgets(profiles_vault, profiles_max_chars=_cost(roomy, first, second))

    tight = _activate(profiles_vault, BOTH_TURN, who=_external())

    assert list(_served(tight)) == [first, ancestor]
    assert [entry["domain"] for entry in tight["domain_profiles"]["omitted"]] == [second]


def test_profile_fitting_refuses_a_reply_if_full_source_access_narrows(profiles_vault, monkeypatch) -> None:
    hidden = _page(profiles_vault, "private", body="A private draft.")
    _refresh(profiles_vault)
    terminal_guard = egress.guard_working_set

    def narrow_access(root, packet, release, **options):
        if "domain_profiles" in packet:
            assert set(_served(packet)) == {"games", "music", "media"}
            _withhold(profiles_vault, hidden, ceiling=0)
            _reset_caches()
        return terminal_guard(root, packet, release, **options)

    monkeypatch.setattr(egress, "guard_working_set", narrow_access)

    packet = _activate(profiles_vault, BOTH_TURN)

    assert packet["abstained"] and not packet.get("continuity")
    assert not packet.get("domain_profiles", {}).get("profiles")
    assert not packet["generation"].get("map_generation")
    assert not packet["generation"].get("freshness_key")
    assert not packet["generation"].get("index_generation")


def test_profile_fitting_refuses_access_narrowed_at_dispatch(profiles_vault, activation_log, monkeypatch) -> None:
    saved = _save_domains(profiles_vault, {"upsert": {"field-survey": {"label": "Field survey"}}})
    assert saved["saved"]
    _refresh(profiles_vault)
    monkeypatch.setattr(dreamer, "delivering", lambda: True)
    monkeypatch.setattr(dreamer, "failure", lambda: {"status": "failed", "since": "2026-04-01T08:00:00Z"})
    _as_mcp_caller(monkeypatch)
    monkeypatch.setattr(capture_sweep, "_proactive_capture_permitted", lambda: True)
    for _ in range(episode_nudge.EPISODE_NUDGE_ACTIVATIONS - 1):
        assert episode_nudge.on_activation(profiles_vault) is None
    postfilter = egress._postfilter

    def narrow_access(command, packet, root, **options):
        if command == "activate_context":
            assert set(_served(packet)) == {"games", "music", "media"}
            assert packet["continuity"]
            _withhold(profiles_vault, f"{PROFILES}/music.md", ceiling=0)
            _reset_caches()
        return postfilter(command, packet, root, **options)

    with monkeypatch.context() as change:
        change.setattr(egress, "_postfilter", narrow_access)
        packet = _activate(profiles_vault, BOTH_TURN, session="retry-profile-activation")

    assert packet["abstained"] and not packet.get("continuity")
    assert not packet.get("domain_profiles", {}).get("profiles")
    assert not packet["generation"].get("map_generation")
    assert not served_context.sidecar_path(profiles_vault).exists()

    governance = _gov_dir(profiles_vault)
    (governance / "scopes" / "patterns.yaml").unlink()
    (governance / "rules" / "patterns-external.yaml").unlink()
    _refresh(profiles_vault)
    retry = _activate(profiles_vault, BOTH_TURN, session="retry-profile-activation")
    assert set(_served(retry)) == {"games", "music", "media"}
    assert (retry.get("vocabulary_delta"), retry.get("upkeep")) == (
        {"entries": [{"registry": "domains", "key": "field-survey", "label": "Field survey"}]},
        {"status": "failed", "since": "2026-04-01T08:00:00Z"},
    )
    assert retry["episode_due"] == {
        "rule": episode_nudge.EPISODE_RULE,
        "activations": episode_nudge.EPISODE_NUDGE_ACTIVATIONS,
    }
    next_turn = _activate(profiles_vault, BOTH_TURN, session="retry-profile-activation")
    assert not {"vocabulary_delta", "upkeep", "episode_due"} & next_turn.keys()
    rows = [json.loads(line) for line in activation_log.read_text().splitlines()]
    assert [(row["outcome"], row["episode_due"]) for row in rows] == [
        ("abstained", False), ("served", True), ("served", False),
    ]


def test_empty_profile_block_cannot_refuse_an_unrelated_turn(profiles_vault, monkeypatch) -> None:
    hidden = _page(profiles_vault, "private", body="A private draft.")
    _refresh(profiles_vault)
    terminal_guard = egress.guard_working_set

    def narrow_access(root, packet, release, **options):
        if "domain_profiles" in packet:
            assert packet["domain_profiles"]["state"] == "empty"
            _withhold(profiles_vault, hidden, ceiling=0)
            _reset_caches()
        return terminal_guard(root, packet, release, **options)

    monkeypatch.setattr(egress, "guard_working_set", narrow_access)

    packet = _activate(profiles_vault, GENERAL_TURN)

    assert not packet["abstained"]
    assert packet["domain_profiles"]["state"] == "empty"


def test_discarded_ownership_proof_does_not_record_delivery(profiles_vault, activation_log, monkeypatch) -> None:
    _as_mcp_caller(monkeypatch)
    monkeypatch.setattr(episode_nudge, "_clock", lambda: 10_000.0)
    monkeypatch.setattr(capture_sweep, "_proactive_capture_permitted", lambda: True)
    for _ in range(episode_nudge.EPISODE_NUDGE_ACTIVATIONS - 1):
        assert episode_nudge.on_activation(profiles_vault) is None
    postfilter = egress._postfilter
    resolve = ownership.resolve
    filtered = False

    def after_filter(command, packet, root, **options):
        nonlocal filtered
        released = postfilter(command, packet, root, **options)
        if command == "activate_context":
            assert set(_served(released)) == {"games", "music", "media"}
            filtered = True
        return released

    def changed_binding(root, **options):
        proof = resolve(root, **options)
        if filtered and root == profiles_vault:
            return replace(proof, binding=(*proof.binding, "changed-binding"))
        return proof

    with monkeypatch.context() as change:
        change.setattr(egress, "_postfilter", after_filter)
        change.setattr(ownership, "resolve", changed_binding)
        with pytest.raises(OpError, match="COLLECTION_STORE_UNAVAILABLE"):
            _activate(profiles_vault, BOTH_TURN, session="retry-ownership")

    [refused] = map(json.loads, activation_log.read_text().splitlines())
    assert refused["outcome"] == "error" and not refused["episode_due"]
    assert not served_context.sidecar_path(profiles_vault).exists()

    retry = _activate(profiles_vault, BOTH_TURN, session="retry-ownership")
    assert retry.get("episode_due") and retry.get("served_context_id")


def test_a_held_profile_is_unchanged_and_spends_no_budget(profiles_vault) -> None:
    roomy = _activate(profiles_vault, GAMES_TURN)
    _set_budgets(profiles_vault, profiles_max_chars=_cost(roomy, "games"))
    first = _activate(profiles_vault, GAMES_TURN)

    second = _activate(profiles_vault, GAMES_TURN, continuity=first["continuity"])

    assert list(_served(first)) == ["games"] and [item["domain"] for item in first["domain_profiles"]["omitted"]] == ["media"]
    held, sent = second["domain_profiles"]["profiles"]
    assert (held["domain"], held["state"], held["lines"]) == ("games", "unchanged", [])
    assert held["generation"] == first["domain_profiles"]["profiles"][0]["generation"]
    assert (sent["domain"], sent["state"]) == ("media", "ready") and second["domain_profiles"]["omitted"] == []


def test_an_edited_profile_is_sent_again_under_a_new_generation(profiles_vault) -> None:
    first = _activate(profiles_vault, GAMES_TURN)
    _profile(profiles_vault, "games", ["games"], _rule("games", "Tactical cooperative play, and tell me the player count."))
    _refresh(profiles_vault)

    second = _activate(profiles_vault, GAMES_TURN, continuity=first["continuity"])

    before = {entry["domain"]: entry for entry in first["domain_profiles"]["profiles"]}
    after = {entry["domain"]: entry for entry in second["domain_profiles"]["profiles"]}
    assert after["games"]["state"] == "ready" and after["games"]["generation"] != before["games"]["generation"]
    assert after["games"]["lines"][0]["text"].endswith("the player count.")
    assert after["media"]["state"] == "unchanged"


def test_profiles_leave_the_turns_allowance_whole(profiles_vault, monkeypatch) -> None:
    on = _activate(profiles_vault, GAMES_TURN, max_chars=700)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PROFILES", "off")
    working_set_runtime.reset_caches_for_tests()
    off = _activate(profiles_vault, GAMES_TURN, max_chars=700)

    assert on["domain_profiles"]["state"] == "ready" and "domain_profiles" not in off
    assert on["budget"]["used_chars"] == off["budget"]["used_chars"] <= 700
    assert on["map"] == off["map"] and on["turn_slice"] == off["turn_slice"]
    assert on["task_context"]["candidates"] == off["task_context"]["candidates"]


def test_a_profile_line_naming_a_hidden_page_is_withheld_without_a_trace(profiles_vault) -> None:
    hidden = _page(profiles_vault, "hidden", body="- [rule] Secret instruction. ^secret\n")
    _withhold(profiles_vault, hidden, ceiling=0)
    _refresh(profiles_vault)
    plain = _activate(profiles_vault, GAMES_TURN, who=_external())
    _profile(profiles_vault, "games", ["games"], _rule("games") + f"- [rule] Follow [[{hidden.removesuffix('.md')}]]. ^link\n")
    _refresh(profiles_vault)

    linked = _activate(profiles_vault, GAMES_TURN, who=_external())

    assert _served(plain) == {"games": [RULE["games"]], "media": [RULE["media"]]}
    assert linked["domain_profiles"] == plain["domain_profiles"]
    # The page's score follows every word, the withheld line's included, so a caller who cannot read a line gets none.
    assert all("score" not in entry["basis"] for entry in linked["domain_profiles"]["profiles"])
    assert "hidden" not in json.dumps(linked["domain_profiles"])

    _profile(profiles_vault, "games", ["games"], f"- [rule] Follow [[{hidden.removesuffix('.md')}]]. ^link\n")
    _refresh(profiles_vault)
    only_hidden = _activate(profiles_vault, GAMES_TURN, who=_external())["domain_profiles"]

    assert [entry["domain"] for entry in only_hidden["profiles"]] == ["media"] and only_hidden["omitted"] == []


def test_a_retyped_global_profile_serves_the_same_stance_lines(profiles_vault) -> None:
    (profiles_vault / PROFILES / "global.md").unlink()
    _page(profiles_vault, "global", "stance: true\n", body=_rule("global"))
    _refresh(profiles_vault)
    marked = _activate(profiles_vault, GENERAL_TURN)["stance"]
    (profiles_vault / KB / "Notes" / "Insights" / "global.md").unlink()
    _profile(profiles_vault, "global", None, _rule("global"))
    _refresh(profiles_vault)

    retyped = _activate(profiles_vault, GENERAL_TURN)["stance"]

    assert [item["text"] for item in marked["items"]] == [RULE["global"]]
    assert [item["text"] for item in retyped["items"]] == [item["text"] for item in marked["items"]]


# --------------------------------------------------------------------------- #
# The continuity token and the catalogue
# --------------------------------------------------------------------------- #


def _tampered(**fields: object) -> str:
    token = working_set_runtime.encode_continuity(
        identity="i", roles_hash="r", conventions_hash="c", generation=0, refs=[], roles=[],
    )
    payload = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    packed = json.dumps({**payload, **fields}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(packed).decode().rstrip("=")


@pytest.mark.parametrize(
    "malformed",
    ["text", 7, ["games"], {"games": 3}, {"x" * 5000: "g"}],
    ids=["string", "number", "list", "non-string generation", "oversized key"],
)
def test_a_malformed_profile_generation_map_reads_as_holding_nothing(malformed) -> None:
    decoded = working_set_runtime.decode_continuity(_tampered(profile_generations=malformed))

    assert decoded is not None and decoded["profile_generations"] == {}


def test_sixteen_profile_generations_fit_the_token_and_more_are_cut() -> None:
    longest = {f"{n:02d}-" + "d" * 61: "g" * 64 for n in range(working_set_runtime.CONTINUITY_MAX_PROFILES)}

    token = working_set_runtime.encode_continuity(
        identity="i", roles_hash="r", conventions_hash="c", generation=0, refs=[], roles=[],
        profile_generations=longest,
    )
    flooded = working_set_runtime.decode_continuity(_tampered(profile_generations={f"d{n}": "g" for n in range(40)}))

    assert len(token) <= working_set_runtime.CONTINUITY_MAX_CHARS
    assert working_set_runtime.decode_continuity(token)["profile_generations"] == longest
    assert len(flooded["profile_generations"]) == working_set_runtime.CONTINUITY_MAX_PROFILES


def test_the_oldest_held_profiles_drop_first() -> None:
    limit = working_set_runtime.CONTINUITY_MAX_PROFILES
    held = {f"old-{n}": "g" for n in range(limit)}
    served = {"profiles": [{"domain": "fresh", "generation": "h", "state": "ready"}]}

    kept = working_set_runtime.held_profile_generations(served, held)

    assert list(kept) == ["fresh", *list(held)[: limit - 1]]


def test_a_catalogue_from_before_profiles_rebuilds_and_lists_them(profiles_vault) -> None:
    catalogue = context_catalogue.ContextCatalogue(profiles_vault)
    catalogue.close()
    db = sqlite3.connect(catalogue.path)
    db.execute("DROP INDEX entries_profile")
    db.execute("ALTER TABLE entries DROP COLUMN profile")
    db.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")
    db.commit()
    db.close()

    rebuilt = _built(profiles_vault)
    try:
        listed = {entry.path.rsplit("/", 1)[-1] for entry in rebuilt.entries_by_id(rebuilt.profile_ids())}
    finally:
        rebuilt.close()

    assert listed == {"global.md", "media.md", "games.md", "music.md", "cooking.md"}


# --------------------------------------------------------------------------- #
# Selection by meaning
# --------------------------------------------------------------------------- #


def test_a_turn_that_names_no_profile_word_but_means_the_games_profile_selects_it(semantic_vault) -> None:
    packet = _activate(semantic_vault, PARAPHRASE_TURN)

    assert packet["domain_profiles"]["selection"] == "semantic"
    assert _served(packet) == {"games": [RULE["games"]], "media": [RULE["media"]]}
    assert _basis(packet) == {
        "games": {"route": "semantic", "score": 0.8, "floor": FLOOR}, "media": {"route": "ancestor", "of": "games"},
    }


def test_a_general_knowledge_turn_selects_no_profile_even_when_both_readings_run(semantic_vault, monkeypatch) -> None:
    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", lambda text: _random_unit("general " + text))

    packet = _activate(semantic_vault, GENERAL_TURN)

    assert packet["domain_profiles"] == {
        "state": "empty", "profiles": [], "omitted": [], "selection": "semantic", "others": OTHERS,
    }


def test_a_small_catalogue_selects_by_meaning_at_the_shipped_floor_from_the_vector_the_task_lane_encoded(
    small_semantic_vault,
) -> None:
    assert activation_conventions.load_conventions(small_semantic_vault).conventions.budget("profile_lexical_floor") == 8.5

    packet = _activate(small_semantic_vault, PARAPHRASE_TURN)

    assert packet["domain_profiles"]["selection"] == "semantic"
    assert _served(packet) == {"games": [RULE["games"]], "media": [RULE["media"]]}


@pytest.mark.parametrize("vault_fixture", ["semantic_vault", "small_semantic_vault"])
def test_selecting_profiles_encodes_the_turn_no_more_often_than_without_them(request, monkeypatch, vault_fixture) -> None:
    root = request.getfixturevalue(vault_fixture)
    calls: list[str] = []
    original = embeddings.embed_activation_query_if_loaded
    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", lambda text: calls.append(text) or original(text))
    _activate(root, PARAPHRASE_TURN)
    with_profiles = len(calls)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PROFILES", "off")
    calls.clear()
    _activate(root, PARAPHRASE_TURN)

    assert with_profiles == len(calls) > 0


def test_without_a_turn_vector_the_paraphrase_selects_nothing_and_the_block_says_it_read_words_only(
    semantic_vault, monkeypatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")

    packet = _activate(semantic_vault, PARAPHRASE_TURN)

    assert packet["domain_profiles"] == {
        "state": "empty", "profiles": [], "omitted": [], "selection": "lexical", "others": OTHERS,
    }


def test_a_resident_index_without_profile_vectors_uses_the_lexical_reading(semantic_vault) -> None:
    index = embeddings.get_embedding_index(semantic_vault)
    for name in ("media", "games", "music", "cooking"):
        index.delete_file(f"{PROFILES}/{name}.md")
    index.all_vectors()
    _set_budgets(semantic_vault)

    packet = _activate(semantic_vault, GAMES_TURN)

    assert packet["domain_profiles"]["selection"] == "lexical"
    assert _served(packet) == {"games": [RULE["games"]], "media": [RULE["media"]]}


def test_an_incidental_shared_word_does_not_select_a_profile_when_the_vector_reading_ran(semantic_vault, monkeypatch) -> None:
    """Defect: on a large vault one ordinary word that a turn shared with a profile reached the keyword floor, and the
    profile was served though its page lay far from the turn. The test vault sets a small keyword floor, which the
    shared word clears, so the same turn shows both readings."""
    _set_budgets(semantic_vault)
    turn = f"{PARAPHRASE_TURN} after a slow drive"

    packet = _activate(semantic_vault, turn)

    assert packet["domain_profiles"]["selection"] == "semantic"
    assert _served(packet) == {"games": [RULE["games"]], "media": [RULE["media"]]}
    assert packet["domain_profiles"]["omitted"] == []
    # Without the vector reading the same word does select the cooking profile: the keyword score reaches its floor.
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    assert "cooking" in _served(_activate(semantic_vault, turn))


def test_a_profile_the_turn_is_about_is_not_pushed_out_by_pages_that_only_share_words(semantic_vault) -> None:
    """Defect: the summed ranking added a 0..1 cosine to an unbounded keyword score, so two pages that shared one word
    each with the turn outranked the page the turn was about, and the cap of two cut that page without a trace."""
    _set_budgets(semantic_vault)

    packet = _activate(semantic_vault, f"{PARAPHRASE_TURN} with analogue slow")

    assert _served(packet) == {"games": [RULE["games"]], "media": [RULE["media"]]}
    assert _basis(packet)["games"] == {"route": "semantic", "score": 0.8, "floor": FLOOR}
    assert packet["domain_profiles"]["omitted"] == []


def test_selected_pages_rank_by_score_against_their_floor_and_a_floor_of_zero_ranks_by_score(monkeypatch) -> None:
    """Defect: the summed ranking put every keyword-selected page above every vector-selected one, so an unembedded
    page's keyword score could push the page the turn is about out of the cap; and a ranking by score over floor
    divides by zero for a vault that sets a floor of 0."""
    scored = {"a.md": 0.9, "b.md": 0.55, "c.md": 0.4}
    worded = {"b.md": 30.0, "c.md": 9.0, "d.md": 12.0, "e.md": 5.0}
    monkeypatch.setattr(domain_profile_selection, "_semantic_scores", lambda root, pages, vector: scored)
    monkeypatch.setattr(domain_profile_selection, "_lexical_scores", lambda *args, **kwargs: worded)
    pages = [f"{name}.md" for name in "abcdef"]

    def select(semantic_floor: float) -> domain_profile_selection.Selection:
        return domain_profile_selection.select(
            Path("."), pages, "a turn", [1.0], semantic_floor=semantic_floor, lexical_floor=8.5, restricted=False,
            lexical=domain_profile_selection.LexicalBasis((), object()),
        )

    # b is selected by its cosine alone, so its 30 keyword points neither rank it nor save c, which fell below the
    # floor; d, which only the keyword reading scored, ranks after every page selected by meaning.
    assert select(0.5).pages == ("a.md", "b.md", "d.md")
    assert select(0.5).readings["d.md"] == domain_profile_selection.PageReading(domain_profile_selection.LEXICAL, 12.0, 8.5)
    assert select(0.0).pages == ("a.md", "b.md", "c.md", "d.md")


def test_a_fully_embedded_vault_runs_no_keyword_query_for_its_profiles(semantic_vault, monkeypatch) -> None:
    """Cost: the keyword query was one catalogue read on every turn, though a page the vector reading scored ignores it."""
    queries: list[None] = []

    def counted(*args, **kwargs):
        queries.append(None)
        return lexstore.search_bm25_result(*args, **kwargs)

    monkeypatch.setattr(domain_profile_selection, "lexstore", _keyword_lexstore(counted))

    packet = _activate(semantic_vault, PARAPHRASE_TURN)

    assert "games" in _served(packet) and queries == []


def test_a_page_not_yet_embedded_keeps_the_keyword_rule_beside_a_page_the_vector_reading_scored(semantic_vault) -> None:
    """Defect: a profile page edited since the last embedding pass has no chunk score, and a rule that asks for one
    would never serve it, though its words match the turn."""
    _set_budgets(semantic_vault)
    index = embeddings.get_embedding_index(semantic_vault)
    index.delete_file(f"{PROFILES}/cooking.md")
    index.all_vectors()

    packet = _activate(semantic_vault, f"{PARAPHRASE_TURN} and slow braises")

    assert packet["domain_profiles"]["selection"] == "semantic"
    assert sorted(_served(packet)) == ["cooking", "games", "media"]
    games, cooking = _basis(packet)["games"], _basis(packet)["cooking"]
    assert games == {"route": "semantic", "score": 0.8, "floor": FLOOR}
    assert (cooking["route"], cooking["floor"]) == ("lexical", SMALL_VAULT_LIMITS["profile_lexical_floor"])
    assert cooking["score"] >= cooking["floor"]


def test_a_selected_profile_that_the_domain_cap_cuts_is_listed_with_its_basis(semantic_vault) -> None:
    """Defect: a profile the turn was about vanished at `profile_domains_max` and left no trace, so the agent never
    learned that it could read it. None of the three selected domains is an ancestor of another."""
    _set_budgets(semantic_vault, profile_domains_max=2)
    _plant_profile_chunks(semantic_vault, {"games": 0.9, "music": 0.8, "cooking": 0.6})

    packet = _activate(semantic_vault, PARAPHRASE_TURN)

    assert list(_served(packet)) == ["games", "music", "media"]
    assert packet["domain_profiles"]["omitted"] == [{
        "domain": "cooking", "label": "Cooking", "ref": f"{PROFILES}/cooking.md",
        "basis": {"route": "semantic", "score": 0.6, "floor": FLOOR},
    }]
    assert packet["domain_profiles"]["state"] == "ready"
    compact = recall_summary.project(packet)["domain_profiles"]
    assert compact["omitted"] == packet["domain_profiles"]["omitted"]


def test_a_cut_profile_that_is_served_as_an_ancestor_is_not_listed_again(semantic_vault) -> None:
    """Defect: the cut domain `media` is also the parent of both kept domains, so listing it as omitted would tell the
    agent to read on demand a profile that the block already serves."""
    _set_budgets(semantic_vault, profile_domains_max=2)
    _plant_profile_chunks(semantic_vault, {"games": 0.9, "music": 0.8, "media": 0.7})

    packet = _activate(semantic_vault, PARAPHRASE_TURN)

    assert list(_served(packet)) == ["games", "music", "media"]
    assert packet["domain_profiles"]["omitted"] == []


def test_a_changed_score_alone_does_not_resend_a_profile_the_caller_holds(semantic_vault, monkeypatch) -> None:
    """Defect: a basis inside the profile's generation would resend an unchanged profile whenever its score moved with
    the turn's wording, which spends the profile budget again for nothing."""
    other_turn = f"{PARAPHRASE_TURN} and some music"
    moved = {PARAPHRASE_TURN: AXIS, other_turn: _toward_turn(0.9)}
    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", lambda text: moved.get(text, AXIS))
    first = _activate(semantic_vault, PARAPHRASE_TURN)

    second = _activate(semantic_vault, other_turn, continuity=first["continuity"])

    held = {entry["domain"]: entry for entry in second["domain_profiles"]["profiles"]}["games"]
    sent = {entry["domain"]: entry for entry in first["domain_profiles"]["profiles"]}["games"]
    assert (held["state"], held["lines"]) == ("unchanged", [])
    assert held["generation"] == sent["generation"]
    assert held["basis"]["score"] != sent["basis"]["score"] and held["basis"]["route"] == "semantic"


def test_a_vault_floor_decides_whether_a_meaning_match_selects(semantic_vault) -> None:
    _set_budgets(semantic_vault, profile_semantic_floor=0.9, profile_lexical_floor=8.5)

    packet = _activate(semantic_vault, PARAPHRASE_TURN)

    assert packet["domain_profiles"]["profiles"] == [] and packet["domain_profiles"]["selection"] == "semantic"


def test_selecting_profiles_walks_the_vault_no_more_often_than_without_them(profiles_vault, monkeypatch) -> None:
    """The keyword reading takes the checkpoint the request holds; working one out walks every page of the vault."""
    walks: list[None] = []
    original = recall_policy.iter_recall_markdown
    monkeypatch.setattr(recall_policy, "iter_recall_markdown", lambda *args, **kwargs: walks.append(None) or original(*args, **kwargs))
    _activate(profiles_vault, GAMES_TURN)  # the first request fills the caches; count the second of each kind
    walks.clear()
    packet = _activate(profiles_vault, GAMES_TURN)
    with_profiles = len(walks)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PROFILES", "off")
    walks.clear()
    _activate(profiles_vault, GAMES_TURN)

    assert packet["domain_profiles"]["selection"] == "lexical" and "games" in _served(packet)
    assert with_profiles == len(walks)


def _keyword_reading_down(*args, **kwargs):
    raise OSError("lexical index unreadable")


def _keyword_catalogue_behind(*args, **kwargs):
    return lexstore.CatalogQueryResult(None, lexstore.CatalogReadiness("stale", False, "auto"))


@pytest.mark.parametrize("keyword_reading", [_keyword_reading_down, _keyword_catalogue_behind])
def test_a_keyword_reading_that_does_not_run_with_no_turn_vector_leaves_the_profiles_unknown_not_absent(
    profiles_vault, monkeypatch, keyword_reading,
) -> None:
    # Only the profile selection's own reading fails; the turn slice and task context keep theirs.
    monkeypatch.setattr(domain_profile_selection, "lexstore", _keyword_lexstore(keyword_reading))

    packet = _activate(profiles_vault, GAMES_TURN)

    assert packet["domain_profiles"] == {"state": "unavailable", "profiles": [], "omitted": None, "selection": "none"}


def _keyword_lexstore(keyword_reading) -> SimpleNamespace:
    """`lexstore` as the profile selection sees it, with its keyword reading replaced and the budget scope kept real."""
    return SimpleNamespace(
        search_bm25_result=keyword_reading,
        stopping_at_budget=lexstore.stopping_at_budget,
        DEADLINE_STATUS=lexstore.DEADLINE_STATUS,
    )


def test_the_profile_keyword_query_runs_where_the_budget_can_stop_it_and_names_the_stage(
    profiles_vault, monkeypatch
) -> None:
    """Outside a stop scope the budget interrupt did nothing, and the query ran to its end on a starved host."""
    scopes: list[bool] = []

    def deadline_reached(*args, **kwargs):
        scopes.append(lexstore.budget_scope() is not None)
        return lexstore.CatalogQueryResult(None, lexstore.CatalogReadiness(lexstore.DEADLINE_STATUS, False, "auto"))

    monkeypatch.setattr(domain_profile_selection, "lexstore", _keyword_lexstore(deadline_reached))
    budget = request_budget.RequestBudget(seconds=50)
    token = request_budget.set_current(budget)
    try:
        packet = _activate(profiles_vault, GAMES_TURN)
    finally:
        request_budget.reset_current(token)

    assert scopes == [True]
    assert "working_set.profiles" in budget.truncated
    assert packet["domain_profiles"]["state"] == "unavailable"


def test_the_profile_keyword_query_does_not_start_with_less_than_a_stage_reserve_left(
    profiles_vault, monkeypatch
) -> None:
    """The vector reading can take the stage past its gate; the query that follows must not start on what is left."""
    started: list[str] = []

    def never_asked(*args, **kwargs):
        started.append("keyword query")

    monkeypatch.setattr(domain_profile_selection, "lexstore", _keyword_lexstore(never_asked))
    budget = request_budget.RequestBudget(seconds=0.5)
    token = request_budget.set_current(budget)
    try:
        selection = domain_profile_selection.select(
            profiles_vault, ["Knowledge Base/Profiles/games.md"], GAMES_TURN, None,
            semantic_floor=0.0, lexical_floor=0.0, restricted=False,
            lexical=domain_profile_selection.LexicalBasis((), object()),
        )
    finally:
        request_budget.reset_current(token)

    assert started == []
    assert selection.evidence == domain_profile_selection.NONE
    assert "working_set.profiles" in budget.truncated


def test_expiry_during_profile_selection_keeps_the_packet_and_stops_before_page_admission(
    profiles_vault, monkeypatch,
) -> None:
    """A slow profile selection must leave the task's positions complete and stop before profile admission."""
    from evermatter import positions

    compile_positions = positions.compile_block
    select = domain_profile_selection.select
    completed_positions = []

    def read_positions(*args, **kwargs):
        block = compile_positions(*args, **kwargs)
        completed_positions.append(block["state"])
        return block

    def finish_late(*args, **kwargs):
        chosen = select(*args, **kwargs)
        assert chosen.pages
        assert completed_positions
        request_budget.current().deadline = 0.0
        return chosen

    monkeypatch.setattr(positions, "compile_block", read_positions)
    monkeypatch.setattr(domain_profile_selection, "select", finish_late)
    with request_budget.bound_to(50) as budget:
        packet = _activate(profiles_vault, GAMES_TURN)

    assert packet["domain_profiles"]["state"] == "unavailable"
    assert packet["domain_profiles"]["omitted"] is None
    assert domain_profile_selection.BUDGET_STAGE in budget.truncated
    assert not packet["abstained"]


def test_recurrence_cannot_spend_the_time_to_serve_standing_profiles(profiles_vault, monkeypatch) -> None:
    def slow_recurrence(*args, **kwargs):
        request_budget.current().deadline = 0.0

    monkeypatch.setattr(context_views, "_recurrence_block", slow_recurrence)
    with request_budget.bound_to(50) as budget:
        packet = _activate(profiles_vault, GAMES_TURN)

    assert "games" in _served(packet)
    assert "working_set.recurrence" in budget.truncated


def test_a_follow_up_without_content_words_still_needs_a_snapshot_to_read_profiles(profiles_vault) -> None:
    packet = context_views.activation_packet(profiles_vault, 2000, generation={}, turn="What is it?")

    assert packet["domain_profiles"]["state"] == "unavailable"
    assert packet["domain_profiles"]["omitted"] is None


def test_the_framing_names_the_categories_the_vaults_curation_reads_and_hides_them_from_a_restricted_reader(
    profiles_vault,
) -> None:
    """Defect: the framing told the agent to save an unanswered goal and sent it elsewhere for the category, to a
    reference some clients cannot open and then to a call that does not exist, so the goal never reached curation."""
    _write(
        profiles_vault, f"{KB}/_Schema/context-roles.yaml",
        "schema_version: 1\nroles:\n  preferences:\n    add_categories: [house_aim]\n",
    )

    owner = _activate(profiles_vault, GAMES_TURN)["domain_profiles"]["about"]
    restricted = _activate(profiles_vault, GAMES_TURN, who=_external())["domain_profiles"]["about"]

    assert "house_aim" in owner and "requirement" in owner
    assert "`fields.topics`" in owner
    assert restricted and "house_aim" not in restricted and "requirement" not in restricted
    assert "`fields.topics`" not in restricted


# --------------------------------------------------------------------------- #
# The hook and the budgets
# --------------------------------------------------------------------------- #


def test_the_hook_renders_each_served_profile_line_whole_beside_an_unchanged_working_set(profiles_vault, monkeypatch) -> None:
    """A real packet: a profile that took the hook's room would cut the map or the slice, and a cut line is lost."""
    on = _activate(profiles_vault, GAMES_TURN)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PROFILES", "off")
    working_set_runtime.reset_caches_for_tests()
    off = _activate(profiles_vault, GAMES_TURN)
    # A ceiling the working set just fits: a profile charged to it would have to push the map or the slice out.
    cap = len(hook._format_map_with_slice(off, 4000, "")[0])

    on_text, on_complete, *_ = hook._format_map_with_slice(on, cap, "")
    off_text, off_complete, *_ = hook._format_map_with_slice(off, cap, "")

    on_lines = on_text.splitlines()
    rendered = [line for line in on_lines if line.startswith("- profile ")]
    assert rendered == [
        domain_profiles.item_line(entry["label"], {**line, "ref": line["ref"].partition("#")[0]})
        for entry in on["domain_profiles"]["profiles"] for line in entry["lines"]
    ] and len(rendered) == 2
    assert [line for line in on_lines if not line.startswith("- profile")] == off_text.splitlines()
    assert on_complete == off_complete


def test_the_hook_bound_is_the_largest_one_a_vault_may_set() -> None:
    """The hook cannot import the registry, so the largest vault bound is mirrored and pinned here."""
    assert hook._PROFILES_MAX_CHARS == activation_conventions.BUDGET_BOUNDS["profiles_max_chars"][1]
    assert hook._REGISTERS_MAX_CHARS == activation_conventions.BUDGET_BOUNDS["domain_registers_max_chars"][1]

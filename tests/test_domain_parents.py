"""An owner says on a profile page that it builds on another profile, and that profile reaches the page's domain.

The workflow under test is a save of a domain profile page that refines another one: the same commit gives its
domain the other domain as parent in the registry, and the reply says what happened, also when nothing could.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from test_governance_egress import _external, _reset_caches
from test_working_set_withheld_twins import _withhold

from evermatter import commands, source_taxonomy
from evermatter.governance.principal import request_scope

KB = "Knowledge Base"
PROFILES = f"{KB}/Notes/Profiles"
BROAD = f"{PROFILES}/games.md"
NARROW = f"{PROFILES}/board-games.md"
BUILDS_ON = f"- refines [[{PROFILES}/games]]"
REGISTRY = """\
schema_version: 1
domains:
  # Everything that is played.
  games: {label: Games}
  board-games:
    label: Board games  # on a table
"""


def _page(title: str, topic: str, kind: str = "profile") -> str:
    return (
        f"---\ntitle: {title}\ntype: {kind}\nstatus: active\ntopics: [{topic}]\n---\n\n# {title}\n\n"
        f"- [rule] {title} are played with friends. ^rule\n\n## Relations\n\n"
    )


@pytest.fixture
def profiles(vault: Path, owner_scope: None) -> Path:
    (vault / PROFILES).mkdir(parents=True, exist_ok=True)
    (vault / BROAD).write_text(_page("Games", "games"), encoding="utf-8")
    (vault / NARROW).write_text(_page("Board games", "board-games"), encoding="utf-8")
    _write_registry(vault, REGISTRY)
    return vault


def _write_registry(vault: Path, text: str) -> None:
    path = source_taxonomy.registry_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _registry(vault: Path) -> str:
    return source_taxonomy.registry_path(vault).read_text(encoding="utf-8")


def _builds_on(vault: Path, line: str = BUILDS_ON, path: str = NARROW) -> str:
    """Add `line` to the page's relations as an agent does, and return what the reply says beside the result."""
    edit = {
        "path": path, "why": "say what this profile builds on",
        "operation": {"kind": "replace_string", "old_string": "## Relations\n", "new_string": f"## Relations\n\n{line}\n"},
    }
    preview = commands.op_edit_memory(vault, **{**edit, "operation": {**edit["operation"], "validate_only": True}})
    edit["operation"]["transition_token"] = preview["semantic"]["transition_token"]
    result = commands.op_edit_memory(vault, **edit)
    assert line in (vault / path).read_text(encoding="utf-8")
    return " ".join(result["warnings"])


def _create_word_games(vault: Path, relations: str = "") -> str:
    """Create the profile of a further domain as an agent does, and return what the reply says beside the result."""
    page = {
        "title": "Word games", "note_type": "profile", "status": "active", "topics": ["word-games"],
        "content": f"- [rule] Words only, no pictures. ^words\n{relations}",
    }
    preview = commands.op_remember(vault, **page, validate_only=True)
    result = commands.op_remember(
        vault, **page, draft_id=preview["draft_id"], draft_hash=preview["draft_hash"],
        draft_token=preview["draft_token"],
    )
    return " ".join(result["warnings"])


def test_a_profile_that_builds_on_another_gives_its_domain_that_parent(profiles: Path) -> None:
    said = _builds_on(profiles)

    assert source_taxonomy.load_taxonomy(profiles).domain_ancestors("board-games") == ("games",)
    assert "`board-games` now has the parent `games`" in said
    # The owner's own text of the registry stays, and the version before it is kept.
    assert _registry(profiles) == REGISTRY.replace(
        "    label: Board", "    parent: games\n    label: Board"
    )
    kept = [path for path in (profiles / KB).rglob("*.yaml") if path.read_text(encoding="utf-8").endswith(f"\n{REGISTRY}")]
    assert len(kept) == 1


def test_a_new_profile_for_a_new_domain_registers_it_below_the_profile_it_builds_on(profiles: Path) -> None:
    said = _create_word_games(profiles, f"\n## Relations\n\n{BUILDS_ON}\n")

    taxonomy = source_taxonomy.load_taxonomy(profiles)
    assert taxonomy.domain_ancestors("word-games") == ("games",)
    assert "`word-games` now has the parent `games`" in said


def test_a_domain_with_another_parent_keeps_it_and_the_reply_says_so(profiles: Path) -> None:
    _write_registry(profiles, REGISTRY + "    parent: hobbies\n  hobbies: {label: Hobbies}\n")
    before = _registry(profiles)

    assert "`board-games` keeps its parent `hobbies`" in _builds_on(profiles)
    assert _registry(profiles) == before


def test_a_loop_is_not_written_and_the_reply_says_so(profiles: Path) -> None:
    _builds_on(profiles)
    before = _registry(profiles)

    assert "would be a loop" in _builds_on(profiles, f"- refines [[{PROFILES}/board-games]]", BROAD)
    assert _registry(profiles) == before


def test_a_registry_that_may_not_be_written_leaves_the_page_saved_and_says_what_is_missing(profiles: Path) -> None:
    registry = source_taxonomy.registry_path(profiles).relative_to(profiles / KB).as_posix()
    (profiles / KB / "_access.yaml").write_text(f"readonly:\n  - {registry}\n", encoding="utf-8")

    said = _builds_on(profiles)

    assert "may not be written" in said and "`parent: games` on `board-games`" in said
    assert _registry(profiles) == REGISTRY


def test_a_relation_that_does_not_nest_domains_changes_no_registry(profiles: Path) -> None:
    _builds_on(profiles, f"- depends_on [[{PROFILES}/games]]")

    assert _registry(profiles) == REGISTRY


@pytest.mark.parametrize(
    "entry",
    ["", "  board-games:\n", "  board-games: Board games  # short\n", "  board-games: {}\n",
     "  board-games: {label: Board games}\n", "  board-games:\n    parent:  # none yet\n    label: Board games\n",
     "  board-games:\n      # indented by hand\n      label: Board games\n"],
)
def test_every_layout_of_an_entry_takes_a_parent_and_keeps_the_rest(entry: str) -> None:
    text = f"domains:\n  board-game-cafes: {{label: Cafes}}\n{entry}  games: {{label: Games}}\n"
    # A shipped domain has no entry of its own in the file.
    key = "board-games" if entry else next(iter(source_taxonomy.builtin_domains()))

    updated = source_taxonomy.set_parent(text, key, "games")

    assert source_taxonomy.stated_parent(updated, key) == "games"
    for line in text.splitlines():
        assert line.partition("#")[2] in updated  # the owner's comments stay


def test_a_page_that_the_writer_may_not_see_changes_nothing_in_the_reply(profiles: Path) -> None:
    """Catches a hidden page of the same name: it made the relation ambiguous, and the reply then said nothing."""
    hidden = f"{KB}/Notes/Insights/Word games.md"
    (profiles / hidden).write_text(_page("Chess", "chess"), encoding="utf-8")
    (profiles / BROAD).write_text(_page("Games", "games") + "- refines [[Word games]]\n", encoding="utf-8")
    _withhold(profiles, hidden, ceiling=0)
    _reset_caches()

    with request_scope(replace(_external(), administrative_ingress=True)):
        said = _create_word_games(profiles, f"\n## Relations\n\n- depends_on [[{PROFILES}/board-games]]\n")

    assert "`games` did not get `word-games` as its parent, because only the owner" in said, said


def test_the_domain_of_a_hidden_profile_stays_unnamed(profiles: Path) -> None:
    """Catches a reply that names the domain of a page which the writer links by its path and may not see."""
    _withhold(profiles, BROAD, ceiling=0)
    _reset_caches()

    with request_scope(replace(_external(), administrative_ingress=True)):
        said = _builds_on(profiles)

    assert "`games`" not in said and "parent" not in said, said

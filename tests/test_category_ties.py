"""Category ties: an agent proposes a tie between two categories, and a review accepts it.

The workflow under test is an agent saving ties through `schema_memory` on a real vault, and
a reviewer reading `schema.inspect`. Each check names what only a real vault catches: a shipped
tie, a vault tie kind, a tie that slips past its shape or identity checks, a tie accepted
without a proposal, a `would_add` count that is not the complete list's, and a tie that leaks
into the category list or makes pages derive again.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from evermatter import category_ties, commands, freshness, lexstore, semantic_language_registry
from evermatter import find as find_module
from evermatter.cli_ops import OpError
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope
from evermatter.vocabulary import registry

needs_fts5 = pytest.mark.skipif(not lexstore.fts5_available(), reason="this SQLite build lacks FTS5")

KB = "Knowledge Base"


@pytest.fixture(autouse=True)
def _fresh_state() -> Iterator[None]:
    def clear() -> None:
        lexstore.reset_memo()
        lexstore.clear_stores()
        find_module.clear_cache()
        freshness.clear()
        registry.clear_cache()
        semantic_language_registry.clear_cache()

    clear()
    yield
    clear()


# --- Shared fixture helpers (test_widen_categories reuses them) --------------------------------


def write_page(vault: Path, name: str, lines: list[tuple[str, str]], *, updated: str) -> None:
    """One note whose units carry the given `(category, text)` lines, in that order."""
    body = "\n".join(f"- [{category}] {text} ^{name}u{index}" for index, (category, text) in enumerate(lines))
    path = vault / KB / "Notes" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    page_id = uuid.uuid5(uuid.NAMESPACE_URL, f"category-ties:{name}")
    path.write_text(
        f"---\ntype: insight\ntitle: {name}\nexomem_id: {page_id}\nstatus: active\nupdated: {updated}\n"
        f"---\n\n# {name}\n\n{body}\n",
        encoding="utf-8",
    )


def refresh(vault: Path) -> None:
    paths = sorted(vault.rglob("*.md"))
    entries = [(str(path), freshness.stat_signature(path)) for path in paths]
    freshness.seed(vault, "kb", [entry for entry in entries if Path(entry[0]).is_relative_to(vault / KB)])
    freshness.seed(vault, "vault", entries)
    lexstore.ensure_fresh(vault)
    find_module.clear_cache()


def new_vault(tmp_path: Path, pages: Mapping[str, list[tuple[str, str]]]) -> Path:
    """A vault of the given pages; the first page named is the oldest."""
    from conftest import initialize_vault_state_offline

    vault = tmp_path / "ties"
    vault.mkdir()
    initialize_vault_state_offline(vault, source="category ties fixture")
    for day, (name, lines) in enumerate(pages.items(), start=1):
        write_page(vault, name, lines, updated=f"2026-{1 + (day - 1) // 28:02d}-{1 + (day - 1) % 28:02d}")
    refresh(vault)
    return vault


def tie(kind: str, source: str, target: str, review: str = category_ties.PROPOSED) -> dict[str, Any]:
    return {"attributes": {"tie_kind": kind, "from": source, "to": target, "review": review}}


def inspect_ties(vault: Path) -> dict[str, Any]:
    with library_scope():
        return commands.op_schema_memory(vault, "inspect", subject=category_ties.NAME)


def save_ties(vault: Path, upsert: Mapping[str, Any], *, why: str = "the lines these categories name overlap") -> dict:
    with library_scope():
        current = inspect_ties(vault)
        return commands.op_schema_memory(
            vault, "save", subject=category_ties.NAME, proposal={"upsert": dict(upsert)},
            expected_hash=current["content_hash"], why=why,
        )


def accept(vault: Path, *keys: str) -> dict:
    return save_ties(
        vault, {key: {"attributes": {"review": category_ties.ACCEPTED}} for key in keys},
        why="test 1: it added 4 right lines and 1 wrong line",
    )


def propose_and_accept(vault: Path, ties: Mapping[str, tuple[str, str, str]]) -> None:
    save_ties(vault, {key: tie(*spec) for key, spec in ties.items()})
    accept(vault, *ties)


def write_ties_file(vault: Path, ties: Mapping[str, dict[str, Any]]) -> None:
    """The overlay as the owner would edit it by hand, for setups no save makes in one step."""
    path = category_ties.registry_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump({"schema_version": 1, "entries": dict(ties)}),
        encoding="utf-8",
    )
    registry.clear_cache()


def refusal_text(error: BaseException) -> str:
    return " ".join(str(part) for part in (getattr(error, "code", ""), getattr(error, "message", error),
                                            getattr(error, "remediation", "")))


def refused_save(vault: Path, upsert: Mapping[str, Any], **kwargs: Any) -> str:
    """The text of the refusal a tie save gets; fails when the save commits."""
    try:
        reply = save_ties(vault, upsert, **kwargs)
    except (OpError, ValueError) as error:
        return refusal_text(error)
    assert reply.get("valid") is False, reply
    return " ".join(f"{finding['code']} {finding['detail']}" for finding in reply["findings"])


GUEST = RequestPrincipal(audience_id="external", surface="mcp", resolved=True)


# --- 1.2 The registries ------------------------------------------------------------------------


def test_the_shipped_tie_pack_holds_no_tie() -> None:
    """Evermatter ships no tie: a tie in the pack would widen every user's search untested."""
    assert registry.pack_entries(category_ties.PACK) == ()
    assert dict(registry.load(category_ties.SPEC, None).entries) == {}


def test_the_shipped_tie_kinds_declare_only_the_two_implemented_pairs() -> None:
    """Catches a tie kind whose direction and reach code does not follow."""
    kinds = registry.load(category_ties.KIND_SPEC, None).entries

    assert {(entry.attributes["direction"], entry.attributes["reach"], entry.label) for entry in kinds.values()} == {
        (category_ties.DIRECTED, category_ties.TRANSITIVE, "a kind of"),
        (category_ties.SYMMETRIC, category_ties.ONE_STEP, "related to"),
    }


@needs_fts5
def test_a_vault_tie_kind_is_refused(tmp_path: Path) -> None:
    """A vault tie kind would need code that follows it; the save says tie kinds ship with Evermatter."""
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")]})
    with library_scope():
        current = commands.op_schema_memory(vault, "inspect", subject=category_ties.KIND_NAME)
        try:
            reply = commands.op_schema_memory(
                vault, "save", subject=category_ties.KIND_NAME, expected_hash=current["content_hash"],
                why="a third way to tie categories",
                proposal={"upsert": {"opposite-of": {"label": "the opposite of", "attributes": {
                    "direction": category_ties.SYMMETRIC, "reach": category_ties.ONE_STEP}}}},
            )
            text = " ".join(finding["detail"] for finding in reply["findings"])
            assert reply.get("valid") is False
        except (OpError, ValueError) as error:
            text = refusal_text(error)

    assert "tie kinds ship with Evermatter" in text
    assert not category_ties.kind_registry_path(vault).exists()


@needs_fts5
def test_a_tie_saves_inspects_restores_and_derives_no_page_again(tmp_path: Path) -> None:
    """Catches a tie overlay that makes the store derive pages again, and a broken history."""
    from evermatter.vault_store import rederive

    vault = new_vault(tmp_path, {"a": [("goal", "ship it")], "b": [("vision", "a calm kitchen")]})
    save_ties(vault, {"vision-goal": tie("related", "vision", "goal")})
    described = save_ties(vault, {"vision-goal": {"description": "both name where the work is going"}})
    # A save keeps the overlay it replaced as its version, so restoring it undoes that save.
    before_description = described["saved"]["history"]["version"]

    assert rederive.is_overlay_source(vault, category_ties.registry_path(vault).relative_to(vault).as_posix()) is False
    with library_scope():
        history = commands.op_schema_memory(vault, "history", subject=category_ties.NAME)
        restored = commands.op_schema_memory(
            vault, "restore", subject=category_ties.NAME, version=before_description,
            expected_hash=inspect_ties(vault)["content_hash"], why="the description was not needed",
        )
    assert before_description in str(history)
    assert restored["saved"]["content_hash"]
    assert "description" not in inspect_ties(vault)["entries"][0]


# --- 1.3 Shape and identity ----------------------------------------------------------------------


@needs_fts5
@pytest.mark.parametrize(
    ("entry", "named"),
    [
        pytest.param(tie("opposite_of", "goal", "vision"), "tie_kind", id="unknown kind"),
        pytest.param(tie("related", "goal", "goal"), "from and to", id="to itself"),
        pytest.param(tie("related", "Goal Setting", "vision"), "from", id="malformed from"),
        pytest.param(tie("related", "goal", "vision", review="maybe"), "review", id="unknown review"),
    ],
)
def test_a_malformed_tie_is_refused_naming_the_field(tmp_path: Path, entry: dict, named: str) -> None:
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")]})

    text = refused_save(vault, {"bad": entry})

    assert named in text
    assert not category_ties.registry_path(vault).exists()


@needs_fts5
@pytest.mark.parametrize(
    "second",
    [
        pytest.param(tie("related", "goal", "vision"), id="mirrored related tie"),
        pytest.param(tie("related", "vision", "goal"), id="same tie again"),
        pytest.param(tie("related", "vision", "goals"), id="same tie through a shipped alias"),
    ],
)
def test_a_duplicate_tie_is_refused_naming_the_existing_key(tmp_path: Path, second: dict) -> None:
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")]})
    save_ties(vault, {"vision-goal": tie("related", "vision", "goal")})

    text = refused_save(vault, {"goal-vision": second})

    assert "vision-goal" in text
    assert [entry["attributes"]["review"] for entry in inspect_ties(vault)["entries"]] == [category_ties.PROPOSED]


@needs_fts5
def test_a_reversed_kind_of_tie_and_an_unknown_endpoint_are_findings_that_commit(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")], "b": [("menu_direction", "slides down")]})
    save_ties(vault, {"menu-goal": tie("kind_of", "menu_direction", "goal")})

    reversed_tie = save_ties(vault, {"goal-menu": tie("kind_of", "goal", "menu_direction")})
    unknown = save_ties(vault, {"oven-goal": tie("related", "oven_heat", "goal")})

    assert reversed_tie["valid"] and unknown["valid"]
    assert [finding["code"] for finding in reversed_tie["findings"]] == ["TIE_CYCLE"]
    # menu_direction is unregistered but a unit carries it, so only oven_heat is unknown.
    assert [(finding["code"], finding["path"]) for finding in unknown["findings"]] == [
        ("TIE_CATEGORY_UNKNOWN", "entries.oven-goal"),
    ]


@needs_fts5
def test_a_duplicate_a_later_alias_makes_is_a_finding_and_counted_once(tmp_path: Path) -> None:
    """Ties saved apart become one tie when an alias joins their words: a finding, never a refusal."""
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")], "b": [("vision", "a calm kitchen")]})
    write_ties_file(vault, {
        "vision-goal": tie("related", "vision", "goal", category_ties.ACCEPTED),
        "vision-goals": tie("related", "vision", "goals", category_ties.ACCEPTED),
    })

    inspected = inspect_ties(vault)
    widened = category_ties.expand_categories(vault, ["vision"])

    assert [finding["code"] for finding in inspected["findings"]] == ["TIE_ALIAS_DUPLICATE"]
    assert widened.added == ("goal",)


# --- 1.4 Review: propose, preview, accept -------------------------------------------------------


@needs_fts5
def test_a_new_tie_saved_as_accepted_is_refused_saying_it_is_first_proposed(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")]})

    text = refused_save(vault, {"vision-goal": tie("related", "vision", "goal", category_ties.ACCEPTED)})

    assert "first proposed" in text


@needs_fts5
def test_a_proposed_tie_shows_the_exact_count_and_first_ten_units_it_would_add(tmp_path: Path) -> None:
    """Catches a preview count that is not the complete list's, or one that counts lines already found."""
    pages = {f"m{n:02d}": [("menu_direction", f"menu {n} slides")] for n in range(12)}
    pages["both"] = [("menu_direction, direction", "menu on top")]
    pages["exact"] = [("direction", "the list goes down")]
    vault = new_vault(tmp_path, pages)
    with library_scope():
        preview = commands.op_schema_memory(
            vault, "propose", subject=category_ties.NAME,
            proposal={"upsert": {"menu-direction": tie("kind_of", "menu_direction", "direction")}},
        )
    saved = save_ties(vault, {"menu-direction": tie("kind_of", "menu_direction", "direction")})

    for reply in (preview, saved):
        found = reply["would_add"]["menu-direction"]
        # The unit that also carries direction is found already; the twelve others are added.
        assert found["count"] == 12
        assert len(found["units"]) == 10
        assert found["units"][0] == {
            "page": "m11", "unit": found["units"][0]["unit"], "text": "menu 11 slides",
        }
    assert inspect_ties(vault)["entries"][0]["would_add"] == {"count": 12}


@needs_fts5
def test_a_related_tie_counts_the_units_of_either_end_that_lack_the_other(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {
        "a": [("goal", "ship it")], "b": [("vision", "a calm kitchen")],
        "c": [("goal, vision", "both at once")],
    })

    saved = save_ties(vault, {"vision-goal": tie("related", "vision", "goal")})

    assert saved["would_add"]["vision-goal"]["count"] == 2


@needs_fts5
def test_acceptance_is_refused_to_a_guest_and_without_a_reason(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")]})
    save_ties(vault, {"vision-goal": tie("related", "vision", "goal")})
    upgrade = {"vision-goal": {"attributes": {"review": category_ties.ACCEPTED}}}
    current = inspect_ties(vault)["content_hash"]

    with pytest.raises((OpError, ValueError)) as unreasoned:
        with library_scope():
            commands.op_schema_memory(
                vault, "save", subject=category_ties.NAME, proposal={"upsert": upgrade},
                expected_hash=current, why="",
            )
    with request_scope(GUEST):
        guest = commands.op_schema_memory(
            vault, "save", subject=category_ties.NAME, proposal={"upsert": upgrade},
            expected_hash=current, why="test 1 passed",
        )

    assert "why" in refusal_text(unreasoned.value).lower()
    assert guest == {
        "subject": category_ties.NAME, "available": False, "reason": "audience_restricted",
        "remediation": (
            "Only the owner's own connection proposes or accepts category ties; ask the owner to save "
            "this tie from it."
        ),
    }
    assert inspect_ties(vault)["entries"][0]["attributes"]["review"] == category_ties.PROPOSED


@needs_fts5
def test_a_guest_past_the_raw_gate_still_cannot_accept_a_tie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter.vocabulary import contract

    vault = new_vault(tmp_path, {"a": [("goal", "ship it")]})
    save_ties(vault, {"vision-goal": tie("related", "vision", "goal")})
    current = inspect_ties(vault)["content_hash"]
    # The review rule is the second line of defence: it holds even when the gate before it lets a guest in.
    monkeypatch.setattr(contract, "raw_registry_refusal", lambda *args, **kwargs: None)
    monkeypatch.setattr(contract, "admission_refusal", lambda *args, **kwargs: None)

    with request_scope(GUEST):
        try:
            reply = commands.op_schema_memory(
                vault, "save", subject=category_ties.NAME,
                proposal={"upsert": {"vision-goal": {"attributes": {"review": category_ties.ACCEPTED}}}},
                expected_hash=current, why="test 1 passed",
            )
        except (OpError, ValueError) as error:
            refused = refusal_text(error)
        else:
            assert reply.get("valid") is False, reply
            refused = " ".join(f"{finding['code']} {finding['detail']}" for finding in reply["findings"])

    assert "TIE_ACCEPT_OWNER_ONLY" in refused
    assert "only the owner's connection accepts a tie" in refused
    monkeypatch.undo()
    assert inspect_ties(vault)["entries"][0]["attributes"]["review"] == category_ties.PROPOSED


@needs_fts5
def test_a_save_whose_count_cannot_run_is_still_saved_and_says_the_count_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")], "b": [("vision", "a calm kitchen")]})

    def count_down(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("CATEGORY_REGISTRY_UNAVAILABLE: the category registry did not load")

    # The count runs after the commit: its failure must not turn a save that went through into an error.
    monkeypatch.setattr(category_ties, "would_add", count_down)
    saved = save_ties(vault, {"vision-goal": tie("related", "vision", "goal")})
    monkeypatch.undo()

    assert saved["valid"] is True
    assert saved["would_add"] == {
        "vision-goal": {"available": False, "reason": "CATEGORY_REGISTRY_UNAVAILABLE"},
    }
    assert [entry["attributes"]["review"] for entry in inspect_ties(vault)["entries"]] == [category_ties.PROPOSED]


@needs_fts5
def test_an_accepted_tie_leaves_the_inspect_counts_and_a_deprecated_one_stays_in_history(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {"a": [("goal", "ship it")], "b": [("vision", "a calm kitchen")]})
    propose_and_accept(vault, {"vision-goal": ("related", "vision", "goal")})

    accepted = inspect_ties(vault)["entries"][0]
    with library_scope():
        commands.op_schema_memory(
            vault, "save", subject=category_ties.NAME, expected_hash=inspect_ties(vault)["content_hash"],
            proposal={"deprecate": {"vision-goal": None}}, why="test 1: it added more wrong lines than right",
        )
        history = commands.op_schema_memory(vault, "history", subject=category_ties.NAME)

    assert accepted["attributes"]["review"] == category_ties.ACCEPTED and "would_add" not in accepted
    assert inspect_ties(vault)["entries"][0]["status"] == "deprecated"
    assert "test 1: it added more wrong lines than right" in str(history)


# --- 1.5 Ties stay out of the category list -----------------------------------------------------


@needs_fts5
def test_a_tie_adds_nothing_to_the_category_list_or_the_bootstrap_vocabulary(tmp_path: Path) -> None:
    """Catches a tie word that registers a category, or reaches the vocabulary other readers get."""
    from evermatter.vocabulary import bootstrap

    vault = new_vault(tmp_path, {"a": [("goal", "ship it")]})
    with library_scope():
        categories_before = commands.op_schema_memory(vault, "inspect", subject="categories")
        block_before = bootstrap.block(vault, inspect_route="schema_memory")

    propose_and_accept(vault, {"oven-goal": ("related", "oven_heat", "goal")})
    registry.clear_cache()
    semantic_language_registry.clear_cache()
    with library_scope():
        categories_after = commands.op_schema_memory(vault, "inspect", subject="categories")
        block_after = bootstrap.block(vault, inspect_route="schema_memory")

    assert categories_after == categories_before
    assert block_after == block_before


# --- 1.6 Code follows a tie kind's attributes, never its key -------------------------------------


@needs_fts5
def test_a_renamed_kind_of_tie_kind_behaves_the_same(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches code that compares a tie kind's key: a pack that renames kind_of must widen alike."""
    shipped = registry.pack_entries

    def renamed(name: str) -> tuple[registry.Entry, ...]:
        entries = shipped(name)
        if name != category_ties.KIND_PACK:
            return entries
        return tuple(
            dataclasses.replace(entry, key="narrower_than", label="narrower than") if entry.key == "kind_of" else entry
            for entry in entries
        )

    monkeypatch.setattr(registry, "pack_entries", renamed)
    registry.clear_cache()
    vault = new_vault(tmp_path, {"a": [("direction", "points up")], "b": [("menu_direction", "slides down")]})
    write_ties_file(vault, {"menu": tie("narrower_than", "menu_direction", "direction", category_ties.ACCEPTED)})

    widened = category_ties.expand_categories(vault, ["direction"])
    narrower = category_ties.expand_categories(vault, ["menu_direction"])

    assert (widened.added, dict(widened.reasons)) == (("menu_direction",), {"menu_direction": "narrower than direction"})
    assert narrower.added == ()

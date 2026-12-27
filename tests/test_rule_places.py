"""A rule for `Notes/<X>/...` holds at both places of a `root` vault that the value can name: `Notes/<X>/`, and `<X>/`,
where the pages are while a registry names the area. So a save of a registry never takes a page out of a rule.
"""

from __future__ import annotations

import fnmatch
import random
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_access_entry_places import HOME, HOMES_TEXT, NO_HOMES, PLACES, _areas, _save_homes
from test_root_selectors import (
    EXTERNAL,
    KB,
    SCOPE_ID,
    TOKEN,
    _forget,
    _page,
    _withhold,
    _write,
)
from test_root_selectors import _clear_caches as _clear_caches
from test_root_selectors import root_vault as root_vault

from evermatter import commands, homes, layout, note_types
from evermatter.governance import connector_boundary, membership, policy, read_view
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vocabulary import contract

RESIDUAL_ID = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
NOTE = "Notes/Diary/public/open.md"
MOVED_NOTE = "Diary/public/open.md"


def _released(vault: Path, pages: tuple[str, ...] = PLACES) -> set[str]:
    """The `pages` that a restricted caller reads, searches or finds."""
    found = set()
    with request_scope(EXTERNAL):
        found |= {item["id"] for item in commands.op_search(vault, query=TOKEN, limit=50)["results"]}
        found |= {hit["path"] for hit in commands.op_find(vault, query=TOKEN, limit=50)}
        for page in pages:
            try:
                commands.op_get(vault, path=page)
            except ValueError as refused:
                assert str(refused).startswith("NOT_FOUND")
            else:
                found.add(page)
    return found & set(pages)


RULES = {
    "paths": {"paths": '["Notes/Diary/**"]'},
    "paths, with the managed folder in front": {"paths": f'["{KB}/Notes/Diary/**"]'},
    "refs": {"refs": '["Notes/Diary/today.md"]'},
}


# --------------------------------------------------------------------------- #
# A registry changes, and a restricted caller reads
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rule", RULES)
def test_a_page_stays_withheld_when_a_tool_adds_a_home_for_its_folder(root_vault: Path, rule: str) -> None:
    _write(root_vault, PLACES[0], _page("Today"))
    _withhold(root_vault, **RULES[rule])
    assert (_released(root_vault), "Diary" in _areas()) == (set(), False)

    _save_homes(root_vault, {"upsert": {"diary": HOME}})

    assert (_released(root_vault), "Diary" in _areas()) == (set(), True)


@pytest.mark.parametrize("rule", RULES)
def test_a_page_stays_withheld_when_a_tool_removes_the_home_of_its_folder(root_vault: Path, rule: str) -> None:
    _save_homes(root_vault, {"upsert": {"diary": HOME}})
    _withhold(root_vault, **RULES[rule])
    _save_homes(root_vault, {"remove": ["diary"]})
    # The pages of a home stay where they are, and so does one that a sync brings back after the removal.
    _write(root_vault, PLACES[1], _page("Today"))

    assert (_released(root_vault), "Diary" in _areas()) == (set(), False)


@pytest.mark.parametrize("first", [NO_HOMES, HOMES_TEXT], ids=["the file gains the home", "the file loses the home"])
def test_a_rule_holds_in_both_folders_when_the_registry_file_is_written_over(root_vault: Path, first: str) -> None:
    for page in PLACES:
        _write(root_vault, page, _page("Today"))
    _withhold(root_vault, paths='["Notes/Diary/**"]')
    named = []
    for text in (first, NO_HOMES if first == HOMES_TEXT else HOMES_TEXT):
        homes.registry_path(root_vault).write_text(text, encoding="utf-8")
        homes.load(root_vault)  # the next call that reads the homes
        assert _released(root_vault) == set()
        named.append("Diary" in _areas())

    assert sorted(named) == [False, True]


def test_a_rule_for_a_page_that_a_move_left_behind_holds_when_a_home_takes_the_old_folders_name(root_vault: Path) -> None:
    page, other = f"{KB}/Notes/Insights/gasket-history.md", f"{KB}/kept.md"
    for path in (page, other):
        _write(root_vault, path, _page("Gasket history"))
    _write(root_vault, "_Schema/relayout-record.yaml", "schema_version: 1\nrelayouts: {}\n")
    layout.bind(root_vault)
    _withhold(root_vault, paths=f'["{KB}/Notes/Insights/**"]')
    _forget()
    assert layout.at_former_place(page) and _released(root_vault, (page, other)) == set()

    named = HOMES_TEXT.replace("Notes/Diary", f"Notes/{KB}")
    homes.registry_path(root_vault).write_text(named, encoding="utf-8")
    homes.load(root_vault)

    # The folder is a home now, so its other pages are open. The rule still holds for the page of the old area.
    assert KB in _areas() and not layout.at_former_place(page)
    assert _released(root_vault, (page, other)) == {other}


# --------------------------------------------------------------------------- #
# The set of scopes of an item, by each function of the kernel that gives one
# --------------------------------------------------------------------------- #


def _policy(vault: Path, **fields: object) -> policy.Policy:
    """The policy of one scope with these fields, beside a residual scope."""
    _withhold(vault)
    loaded = policy.load(vault)
    scopes = {
        SCOPE_ID: replace(loaded.scopes[SCOPE_ID], **fields),
        RESIDUAL_ID: policy.Scope(id=RESIDUAL_ID, source="rest.yaml", residual=True),
    }
    return replace(loaded, scopes=scopes)


def _of_page(vault: Path, path: str, compiled: policy.Policy) -> frozenset[str]:
    return membership.evaluate_subject(vault, membership.MarkdownSubject(path=path), compiled, None)


def _of_malformed_page(vault: Path, path: str, compiled: policy.Policy) -> frozenset[str]:
    subject = membership.MarkdownSubject(path=path, frontmatter_valid=False)
    return membership.evaluate_subject(vault, subject, compiled, None)


def _of_file(vault: Path, path: str, compiled: policy.Policy) -> frozenset[str]:
    return membership.evaluate_path_only(vault, path, compiled).require_classified()


def _of_file_unread(vault: Path, path: str, compiled: policy.Policy) -> frozenset[str]:
    return membership.evaluate_path_only(vault, path, compiled, resolve_bytes=False).require_classified()


def _of_metadata(_vault: Path, path: str, compiled: policy.Policy) -> frozenset[str]:
    return membership.evaluate_metadata(membership.MetadataSubject(path=path), compiled)


KERNEL: dict[str, Callable[[Path, str, policy.Policy], frozenset[str]]] = {
    "page": _of_page,
    "page with malformed frontmatter": _of_malformed_page,
    "path of a page to come": membership.evaluate_path_selectors,
    "file": _of_file,
    "file, unread": _of_file_unread,
    "row of a collection": _of_metadata,
}


@pytest.mark.parametrize("scopes_of", KERNEL.values(), ids=KERNEL)
def test_an_item_at_the_other_place_joins_the_scope_and_keeps_the_scopes_that_it_had(root_vault: Path, scopes_of) -> None:
    compiled = _policy(root_vault, paths=("Notes/Diary/**",))

    assert "Diary" not in _areas()
    assert scopes_of(root_vault, "Notes/Diary/a.png", compiled) == {SCOPE_ID}
    assert scopes_of(root_vault, "Diary/a.png", compiled) == {SCOPE_ID, RESIDUAL_ID}
    assert scopes_of(root_vault, "Garden/a.png", compiled) == {RESIDUAL_ID}


def test_a_rule_for_a_compiled_area_holds_the_folder_as_written_too(root_vault: Path) -> None:
    """Catches a page in `Notes/Insights/` that a rule with exactly that name leaves out."""
    compiled = _policy(root_vault, paths=("Notes/Insights/**",))

    assert "Insights" in _areas()
    assert _of_page(root_vault, "Insights/a.md", compiled) == {SCOPE_ID}
    assert _of_page(root_vault, "Notes/Insights/a.md", compiled) == {SCOPE_ID, RESIDUAL_ID}


def test_the_selectors_alone_give_an_item_at_the_other_place_no_residual_scope(root_vault: Path) -> None:
    compiled = _policy(root_vault, refs=("Notes/Diary/today.md",))

    found = [membership.evaluate_metadata_selectors(membership.MetadataSubject(path=page), compiled) for page in PLACES]

    assert found == [{SCOPE_ID}, {SCOPE_ID}]


def test_a_folder_at_the_other_place_joins_the_scope_that_names_it(root_vault: Path) -> None:
    compiled = _policy(root_vault, paths=("Notes/Diary",))

    assert membership.evaluate_path_selectors(root_vault, "Diary", compiled, known_directory=True) == {SCOPE_ID}


def test_a_file_whose_exclude_needs_its_metadata_stays_possible_at_the_other_place(root_vault: Path) -> None:
    compiled = _policy(root_vault, paths=("Notes/Diary/**",), exclude_tags=("open",))
    outcomes = [
        membership.evaluate_path_only(root_vault, path, compiled, resolve_bytes=False, include_possible_scopes=True)
        for path in ("Notes/Diary/a.png", "Diary/a.png")
    ]

    assert [(item.state, SCOPE_ID in item.scope_ids, item.possible_scope_ids) for item in outcomes] == [
        ("unresolved", False, {SCOPE_ID, RESIDUAL_ID})] * 2


@pytest.mark.parametrize("scopes_of", KERNEL.values(), ids=KERNEL)
@pytest.mark.parametrize("excludes", ["exclude_paths", "exclude_refs"])
def test_an_exclude_follows_the_registry_only_in_a_scope_that_selects_both_folders(
    root_vault: Path, scopes_of, excludes: str
) -> None:
    """Catches a folder that its own rule leaves open, and that the other place of the rule closes."""
    values = ("Notes/Diary/public/**",) if excludes == "exclude_paths" else (NOTE,)
    of_folder, of_all = (_policy(root_vault, paths=(paths,), **{excludes: values}) for paths in ("Notes/Diary/**", "**"))

    def held(compiled: policy.Policy) -> list[bool]:
        return [SCOPE_ID in scopes_of(root_vault, page, compiled) for page in (NOTE, MOVED_NOTE)]

    assert (held(of_folder), held(of_all)) == ([False, False], [False, True])
    homes.registry_path(root_vault).write_text(HOMES_TEXT, encoding="utf-8")
    homes.load(root_vault)
    assert (held(of_folder), held(of_all)) == ([False, False], [True, False])


def test_a_stored_file_and_its_page_each_join_the_scope_that_holds_the_file_at_the_other_place(root_vault: Path) -> None:
    """A caller gets a file only when the scopes of the file and those of its page both let them, so both name this one."""
    for name in ("plan", "sketch"):
        _write(root_vault, f"Diary/{name}.png", "picture")
        _write(root_vault, f"Diary/{name}.png.md", f"---\ntype: source\ntitle: The {name}\n---\n\nA {name}.\n")
    compiled = _policy(root_vault, refs=("Notes/Diary/plan.png",))
    denied = connector_boundary.Ceiling(frozenset({SCOPE_ID}))
    files = ("Diary/plan.png", "Diary/sketch.png")

    sets = [membership.evaluate_path_only(root_vault, path, compiled).require_subjects() for path in files]

    assert [[SCOPE_ID in scopes for scopes in of_file] for of_file in sets] == [[True, True], [False, False]]
    assert [connector_boundary._permits_membership(root_vault, path, denied, compiled) for path in files] == [False, True]


def test_an_exclude_of_another_kind_lets_a_page_out_at_the_other_place_too(root_vault: Path) -> None:
    compiled = _policy(root_vault, paths=("Notes/Diary/**",), exclude_tags=("open",))
    pages = [membership.MarkdownSubject(path=page, tags=("open",)) for page in PLACES]

    assert [membership.evaluate_subject(root_vault, page, compiled, None) for page in pages] == [{RESIDUAL_ID}] * 2


def test_a_scope_that_serves_a_read_view_keeps_one_place(root_vault: Path) -> None:
    """A read view admits what is in its scope, so one more page there would open it."""
    compiled = _policy(root_vault, paths=("Notes/Diary/**",), serves_view=read_view.SERVED[0])

    assert [_of_page(root_vault, page, compiled) for page in PLACES] == [{SCOPE_ID}, {RESIDUAL_ID}]


@pytest.mark.parametrize(
    ("value", "page"),
    [
        ("Notes/**", "Diary/today.md"),
        ("Notes/Di*/**", "Diary/today.md"),
        ("Notes/Sources/**", "Sources/Articles/valve.md"),
        ("Notes/entities/**", "Entities/People/valve.md"),
        ("Notes/today.md", "today.md"),
    ],
)
def test_a_value_that_names_no_area_of_the_vault_has_one_place(root_vault: Path, value: str, page: str) -> None:
    compiled = _policy(root_vault, paths=(value,), refs=(value,))

    assert _of_page(root_vault, page, compiled) == {RESIDUAL_ID}


# --------------------------------------------------------------------------- #
# What a save of a registry says about an exclude
# --------------------------------------------------------------------------- #

EXCLUDE = f"{KB}/Notes/Diary/public/**"


def _moved(answer: dict) -> list[str]:
    return [item["detail"] for item in answer["findings"] if item["code"] == "SCOPE_EXCLUDE_MOVES"]


def _schema(vault: Path, operation: str, **arguments: object) -> dict:
    with request_scope(owner_principal(surface="mcp")):
        if operation not in ("inspect", "propose"):
            arguments |= {"expected_hash": homes.load(vault).content_hash, "why": "keep the days together"}
        return commands.op_schema_memory(vault, subject="homes", operation=operation, **arguments)


def test_a_change_of_the_homes_names_each_exclude_that_it_gives_another_folder(root_vault: Path) -> None:
    _withhold(root_vault, paths='["Notes/Diary/**"]', exclude_paths=f'["{EXCLUDE}", "Notes/Insights/**", "Diary/a.md"]')
    added = {"upsert": {"diary": HOME}}
    opens = (
        f"with this change the exclude `{EXCLUDE}` of the scope Insights stands for `Diary/public/**` and no longer for "
        "`Notes/Diary/public/**`, so a value that selects both folders, such as `**`, takes in the pages there; change "
        "the scope in _Governance/scopes/insights.yaml if that is not what you want"
    )
    garden = {"label": "Garden", "attributes": {"folder": "Notes/Garden", "topics": ["plants"]}}
    first = _schema(root_vault, "save", proposal={"upsert": {"garden": garden}})
    proposed, saved = (_schema(root_vault, step, proposal=added) for step in ("propose", "save"))
    renamed = _schema(root_vault, "save", proposal={"upsert": {"diary": {**HOME, "label": "Days"}}})
    restored = _schema(root_vault, "restore", version=first["saved"]["history"]["version"])

    assert [_moved(answer) for answer in (first, proposed, saved, renamed)] == [[], [opens], [opens], []]
    (back,) = _moved(restored)
    assert "stands for `Notes/Diary/public/**` and no longer for `Diary/public/**`" in back
    # A compact answer drops the findings and keeps the warnings.
    assert [answer["warnings"] for answer in (saved, restored)] == [
        [f"SCOPE_EXCLUDE_MOVES: {detail}"] for detail in (opens, back)]


def test_a_home_below_a_compiled_area_moves_no_exclude(root_vault: Path) -> None:
    """Catches a notice that says the exclude left `Insights/`, which the note types still name."""
    exclude = f"{KB}/Notes/Insights/public/**"
    _withhold(root_vault, paths='["Notes/Insights/**"]', exclude_paths=f'["{exclude}"]')
    first = _schema(root_vault, "save", proposal={
        "upsert": {"garden": {"label": "Garden", "attributes": {"folder": "Notes/Garden", "topics": ["plants"]}}}})
    harbour = {"label": "Harbour", "attributes": {"folder": "Notes/Insights/Harbour", "topics": ["ships"]}}
    saved = _schema(root_vault, "save", proposal={"upsert": {"harbour": harbour}})
    restored = _schema(root_vault, "restore", version=first["saved"]["history"]["version"])

    assert saved["valid"] and restored["valid"]
    assert [_moved(answer) for answer in (saved, restored)] == [[], []]


def test_only_the_owner_reads_which_exclude_a_change_of_the_homes_moves(root_vault: Path) -> None:
    _withhold(root_vault, paths='["Notes/Diary/**"]', exclude_paths=f'["{EXCLUDE}"]')
    before, after = (homes.SPEC.adapter.parse(text, "hash") for text in (NO_HOMES, HOMES_TEXT))

    assert len(contract._moved_excludes(root_vault, homes.SPEC, before, after)) == 1
    with request_scope(EXTERNAL):
        assert contract._moved_excludes(root_vault, homes.SPEC, before, after) == []


def test_the_homes_of_a_private_registry_move_no_exclude(root_vault: Path) -> None:
    """Catches a notice for homes that name no area."""
    _withhold(root_vault, paths='["Notes/Diary/**"]', exclude_paths=f'["{EXCLUDE}"]')
    before, after = (homes.SPEC.adapter.parse(text, "hash") for text in (NO_HOMES, HOMES_TEXT))

    assert contract._moved_excludes(root_vault, replace(homes.SPEC, instance_id="private"), before, after) == []


def _too_large(path: Path) -> None:
    path.write_text("# " + "x" * 300_000, encoding="utf-8")


def _a_link(path: Path) -> None:
    kept = path.with_name("elsewhere.yaml")
    kept.write_text(path.read_text(encoding="utf-8") if path.exists() else "", encoding="utf-8")
    path.unlink(missing_ok=True)
    path.symlink_to(kept)


@pytest.mark.parametrize("damage", [_too_large, _a_link])
@pytest.mark.parametrize("exclude", [EXCLUDE, None])
def test_a_registry_that_cannot_be_read_refuses_no_change_of_the_other(
    root_vault: Path, damage: Callable[[Path], None], exclude: str | None
) -> None:
    """Catches a restore, the way back, that the state of another file stops."""
    _withhold(root_vault, paths='["Notes/Diary/**"]', **({"exclude_paths": f'["{exclude}"]'} if exclude else {}))
    garden = {"label": "Garden", "attributes": {"folder": "Notes/Garden", "topics": ["plants"]}}
    first = _schema(root_vault, "save", proposal={"upsert": {"garden": garden}})
    _schema(root_vault, "save", proposal={"upsert": {"diary": HOME}})
    note_types.overlay_path(root_vault).parent.mkdir(parents=True, exist_ok=True)
    damage(note_types.overlay_path(root_vault))

    restored = _schema(root_vault, "restore", version=first["saved"]["history"]["version"])

    assert (restored["valid"], restored["removed_keys"]) == (True, ["diary", "garden"])
    said = [item["code"] for item in restored["findings"] if item["code"].startswith("SCOPE_")]
    assert said == (["SCOPE_EXCLUDES_UNCHECKED"] if exclude else [])


def test_homes_that_cannot_be_read_refuse_no_note_type(root_vault: Path) -> None:
    _withhold(root_vault, paths='["Notes/Diary/**"]', exclude_paths=f'["{EXCLUDE}"]')
    named = replace(note_types.SPEC, adapter=SimpleNamespace(area_folders=frozenset))
    assert [item["code"] for item in contract._moved_excludes(root_vault, named, (), ("Notes/Diary",))] == [
        "SCOPE_EXCLUDE_MOVES"]
    _a_link(homes.registry_path(root_vault))

    assert [item["code"] for item in contract._moved_excludes(root_vault, named, (), ("Notes/Diary",))] == [
        "SCOPE_EXCLUDES_UNCHECKED"]


# --------------------------------------------------------------------------- #
# Any policy, in both layouts
# --------------------------------------------------------------------------- #

_VALUES = (
    "Notes/Diary/**", "Notes/Diary/today.md", "Notes/Garden/*", "Notes/Insights/**", "Notes/**", "Diary/**", "Garden/**",
    "Notes/Sources/**", "Notes/Diary/public/**", f"{KB}/Notes/Garden/**", f"{KB}/Notes/Diary/**", "**/today.md", "*.md",
)
_PATHS = tuple(
    f"{folder}/{leaf}"
    for folder in ("Notes/Diary", "Diary", "Notes/Garden", "Garden", "Insights", "Notes/Insights", "Sources", "Diary/public")
    for leaf in ("today.md", "week.md")
)


def _any_policy(dice: random.Random, compiled: policy.Policy) -> policy.Policy:
    def some(chance: float) -> tuple[str, ...]:
        return tuple(dice.sample(_VALUES, dice.randint(1, 3))) if dice.random() < chance else ()

    scopes = {
        f"scope-{number}": policy.Scope(
            id=f"scope-{number}", source=f"{number}.yaml", paths=some(0.7), refs=some(0.4), tags=("open",) * dice.randint(0, 1),
            exclude_paths=some(0.4), exclude_refs=some(0.2), exclude_tags=("open",) * (dice.random() < 0.2),
            serves_view=read_view.SERVED[0] if number == 0 and dice.random() < 0.3 else None,
        )
        for number in range(3)
    }
    if dice.random() < 0.7:
        scopes[RESIDUAL_ID] = policy.Scope(id=RESIDUAL_ID, source="rest.yaml", residual=True)
    return replace(compiled, scopes=scopes)


@pytest.mark.parametrize("nested", [False, True], ids=["root", "nested"])
def test_no_policy_takes_a_scope_from_an_item_and_a_nested_vault_reads_as_before(
    root_vault: Path, monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    """The set with every place holds the set of the single reading, so the level of an item can only fall."""
    homes.registry_path(root_vault).write_text(HOMES_TEXT, encoding="utf-8")  # `Diary` is an area, `Garden` is none
    compiled = _policy(root_vault)
    base = f"{KB}/" if nested else ""
    if nested:
        layout.kbdir.unbind()
        monkeypatch.setattr(layout, "_read_areas", lambda *_args: pytest.fail("a nested vault read its registries"))
    dice, more, matched = random.Random(7), 0, [0]
    match = fnmatch.fnmatchcase

    def counted(path: str, pattern: str) -> bool:
        matched[0] += 1
        return match(path, pattern)

    monkeypatch.setattr(membership.fnmatch, "fnmatchcase", counted)

    def answers(drawn: policy.Policy, path: str) -> tuple[list[frozenset[str]], int]:
        matched[0] = 0
        subject = membership.MarkdownSubject(path=base + path, tags=("open",) * (len(path) % 2))
        found = [
            membership.evaluate_subject(None, subject, drawn, None, public_storage=False),
            membership.evaluate_metadata(subject, drawn),
            membership.evaluate_metadata_selectors(subject, drawn),
        ]
        if not any(scope.tags for scope in drawn.scopes.values()):  # a tag of a page with malformed frontmatter is unknown
            unread = replace(subject, frontmatter_valid=False)
            found.append(membership.evaluate_subject(None, unread, drawn, None, public_storage=False))
        return found, matched[0]

    for _ in range(150):
        drawn = _any_policy(dice, compiled)
        for path in dice.sample(_PATHS, 5):
            every, calls = answers(drawn, path)
            with monkeypatch.context() as single:
                single.setattr(membership, "_other_place_scopes", lambda *_args, **_kwargs: frozenset())
                one, calls_of_one = answers(drawn, path)
            assert all(wide >= narrow for wide, narrow in zip(every, one, strict=True))
            # A plan supplies how the target layout reads a path, and gets what that layout then serves.
            planned = layout.Reading(layout.kbdir.bound().layout, layout.selector_areas() or layout.Areas(frozenset()))
            subject = membership.MarkdownSubject(path=base + path, tags=("open",) * (len(path) % 2))
            assert membership.evaluate_subject(
                None, subject, drawn, None, reading=planned, public_storage=False) == every[0]
            more += every != one
            if nested:
                assert (every, calls) == (one, calls_of_one)

    assert (more > 0) is not nested

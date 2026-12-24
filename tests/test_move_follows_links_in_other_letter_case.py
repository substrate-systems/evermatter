"""A move follows a link that spells the page's path in another letter case.

Such a link resolves to the page by the resolver's last step, so it is an inbound link like an exact
one. Each test runs in file mode and in store mode where both can hold its pages.
"""

from __future__ import annotations

import bisect
import contextlib
import hashlib
import itertools
import json
from collections.abc import Iterator
from pathlib import Path

import _vault_backend
import pytest
import test_derived_identifier_egress as egress_suite
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_collection_store_migration import WORK
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (  # noqa: F401  (the store-mode vault)
    _lease_environment,
    vault,
)

from evermatter import (
    curation,
    freshness,
    lexstore,
    link_summary,
    list_inbound_links,
    memory_refs,
    move_file,
    path_mentions,
    prior_claims,
    repoint_links,
    semantic_units,
    unit_references,
)
from evermatter import find as find_module
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import aliases, conversion
from evermatter.governance import connector_boundary
from evermatter.governance.principal import library_scope, request_scope
from evermatter.init import init_vault
from evermatter.vault_store import derivation, write
from evermatter.vault_store import read as store_read
from evermatter.vault_store import targets as store_targets

# The store-mode fixtures, re-exported by assignment as the store suites do.
stored, writer, served = read_write.stored, read_write.writer, write_path.served
granted_writer = egress_suite.granted_writer

NOTES = "Knowledge Base/Notes"
OLD = f"{NOTES}/Food/Butter.md"
NEW = f"{NOTES}/Kitchen/Butter.md"
LINKER = f"{NOTES}/Shopping.md"
EVIDENCE = "Knowledge Base/Evidence/Trial/tasting.md"
WRONG_CASE = "[[Knowledge Base/Notes/food/Butter]]"
SHORT = "[[Notes/food/Butter]]"
RIGHT = f"[[{NEW[:-3]}]]"
IDENTITY = "exomem_id: 6f1c1f1e-8a55-4a53-9d3b-0a4b1f3f7c11\n"
LEFT_PATH = "moved_from:\n- path: Knowledge Base/Notes/food/Butter.md\n"


def _text(title: str, body: str, extra: str = "") -> str:
    return f"---\n{extra}title: {title}\ntype: note\n---\n# {title}\n\n{body}\n"


BUTTER = _text("Butter", "Churned.", IDENTITY)


@pytest.fixture(params=["file", "store"])
def root(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    if request.param == "store":
        return request.getfixturevalue("served")
    vault_root = tmp_path / "file-vault"
    init_vault(vault_root)
    return vault_root


def _save(root: Path, pages: dict[str, str]) -> None:
    vault_module.batch_atomic_write(
        [write_path.planned(root, rel, text, create_only=True) for rel, text in pages.items()],
        vault_root=root, post_commit_fanout=False,
    )
    # File mode reads identities and left paths from this index; a store keeps its own rows.
    memory_refs.ReferenceIndex(root).rebuild_all()


def _overwrite(root: Path, rel: str, text: str) -> None:
    vault_module.batch_atomic_write(
        [write_path.planned(root, rel, text)], vault_root=root, post_commit_fanout=False,
    )


def _bytes(root: Path, rel: str) -> str:
    raw = vault_module.served_page_bytes(root, rel)
    assert raw is not None, rel
    return raw.decode("utf-8")


def _move(root: Path, old: str = OLD, new: str = NEW, **arguments) -> tuple[dict, dict]:
    """The preview of a move and its result, committed with the preview's approval."""
    preview = move_file.move_file(root, old_path=old, new_path=new, preview=True, **arguments)
    result = move_file.move_file(
        root, old_path=old, new_path=new, preview_digest=preview.preview_digest, **arguments
    )
    return preview.as_dict(), result.as_dict()


def _links(root: Path, target: str = OLD) -> list[tuple[str, str]]:
    many = vault_module.find_inbound_wikilinks_many(root, [target])[target]
    single = vault_module.find_inbound_wikilinks(root, target)
    assert many == single
    return [(link.path, link.raw_target) for link in many]


def test_an_ordinary_page_follows_the_move_with_alias_and_anchor(root: Path) -> None:
    body = (
        f"Buy {WRONG_CASE}, [[Knowledge Base/notes/Food/BUTTER#Salted|the salted one]] and [[{OLD[:-3]}]].\n\n"
        "```\n[[Knowledge Base/Notes/FOOD/Butter]]\n```"
    )
    _save(root, {OLD: BUTTER, LINKER: _text("Shopping", body)})

    preview, result = _move(root)

    assert preview["referrers"] == [{"path": LINKER, "outcome": move_file.REWRITTEN}]
    assert preview["wikilinks_updated"] == result["wikilinks_updated"] == 3
    assert result["files_touched"] == [LINKER]
    assert _bytes(root, LINKER) == _text("Shopping", (
        f"Buy {RIGHT}, [[{NEW[:-3]}#Salted|the salted one]] and {RIGHT}.\n\n"
        "```\n[[Knowledge Base/Notes/FOOD/Butter]]\n```"
    ))


def test_a_link_without_the_managed_root_keeps_that_form(root: Path) -> None:
    _save(root, {OLD: BUTTER, LINKER: _text("Shopping", "Buy [[Notes/food/BUTTER]] or [[knowledge base/Notes/Food/Butter]].")})

    _move(root)

    assert _bytes(root, LINKER) == _text("Shopping", f"Buy [[Notes/Kitchen/Butter]] or {RIGHT}.")


def test_a_letter_outside_ascii_matches_in_another_case(root: Path) -> None:
    old, new = f"{NOTES}/Käse/Öl.md", f"{NOTES}/Kitchen/Öl.md"
    _save(root, {old: _text("Pressed oil", "Pressed."), LINKER: _text("Shopping", "Buy [[Notes/KÄSE/öl]].")})

    preview, _result = _move(root, old, new)

    assert preview["referrers"] == [{"path": LINKER, "outcome": move_file.REWRITTEN}]
    assert _bytes(root, LINKER) == _text("Shopping", "Buy [[Notes/Kitchen/Öl]].")


def test_the_moved_pages_own_link_follows_the_move(root: Path) -> None:
    _save(root, {OLD: BUTTER.replace("Churned.", f"See {WRONG_CASE}.")})

    _move(root)

    assert f"See {RIGHT}." in _bytes(root, NEW)


def test_an_append_only_page_is_repointed_once_the_preview_is_approved(root: Path) -> None:
    text = _text("Tasting", f"Compared with {WRONG_CASE}.")
    _save(root, {OLD: BUTTER, EVIDENCE: text})

    with pytest.raises(move_file.MoveFileError):
        move_file.move_file(root, old_path=OLD, new_path=NEW)
    preview, _result = _move(root)

    assert preview["referrers"] == [{"path": EVIDENCE, "outcome": move_file.REPOINTED}]
    assert _bytes(root, EVIDENCE) == text.replace(WRONG_CASE, RIGHT)


def test_an_append_only_page_refuses_a_page_without_an_identity_as_for_an_exact_link(root: Path) -> None:
    answers = []
    for name, link in {"Butter": "[[Notes/food/Butter]]", "Cream": "[[Notes/Food/Cream]]"}.items():
        old = f"{NOTES}/Food/{name}.md"
        _save(root, {old: _text(name, "Churned."), f"Knowledge Base/Evidence/Trial/{name}-test.md": _text("T", link)})
        preview = move_file.move_file(root, old_path=old, new_path=f"{NOTES}/Kitchen/{name}.md", preview=True)
        answers.append([(row["outcome"], row.get("code")) for row in preview.as_dict()["referrers"]])

    assert answers[0] == answers[1] == [(move_file.REFUSED, "APPEND_ONLY")]


@pytest.fixture(params=["file", "store"])
def backend(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The mode of the vaults that `egress_suite._materialize` builds; that suite's own fixture is autouse."""
    token = _vault_backend._BACKEND.set(request.param)
    if request.param == "store":
        lease = _lease_environment(request.getfixturevalue("tmp_path"), request.getfixturevalue("coordinator_url"))
        for key, value in lease.items():
            monkeypatch.setenv(key, value)
    yield
    _vault_backend._BACKEND.reset(token)


@pytest.mark.usefixtures("granted_writer", "backend")
def test_a_page_withheld_from_the_mover_is_treated_as_with_an_exact_link(tmp_path: Path) -> None:
    """The mover's answers equal those of a vault without the page, and the page ends as an exact link ends."""
    diary = f"{egress_suite.WITHHELD_DIR}/diary.md"
    exact = f"[[{OLD[:-3]}]]"
    vaults = {
        name: egress_suite._materialize(tmp_path / name / "vault", {
            OLD: BUTTER, LINKER: _text("Shopping", f"Buy {link}."),
            **({diary: _text("Diary", f"I ate {link}.")} if hidden else {}),
        }, "external")
        for name, link, hidden in (("case", WRONG_CASE, True), ("exact", exact, True), ("without", WRONG_CASE, False))
    }
    for vault_root in vaults.values():
        memory_refs.ReferenceIndex(vault_root).rebuild_all()

    def move(vault_root: Path, principal, **arguments) -> dict:
        answer = egress_suite._call(
            vault_root, principal, "manage_memory_file", operation="move", old_path=OLD, new_path=NEW, **arguments
        )
        assert "__error__" not in answer, answer
        return answer

    writer_role = egress_suite._writer("external")
    previews = {name: move(vault_root, writer_role, validate_only=True) for name, vault_root in vaults.items()}
    results = {name: move(vault_root, writer_role) for name, vault_root in vaults.items()}

    row = {"path": LINKER, "outcome": move_file.REWRITTEN}
    assert previews["case"]["referrers"] == previews["without"]["referrers"] == [row]
    said = [answer.get("outcome") or answer["user_summary"] for answer in results.values()]
    assert said[0] == said[1] == said[2]
    assert "Withheld" not in json.dumps([previews["case"], results["case"]])
    assert _bytes(vaults["case"], LINKER) == _text("Shopping", f"Buy {RIGHT}.")
    assert _bytes(vaults["case"], diary).replace(WRONG_CASE, exact) == _bytes(vaults["exact"], diary)


@pytest.mark.parametrize(
    ("root", "named_by"),
    [("file", "a path it left"), ("store", "a path it left"), ("file", "its title"), ("store", "its title")],
    indirect=["root"],
)
def test_a_link_that_names_another_existing_page_is_untouched(root: Path, named_by: str) -> None:
    """Control."""
    toast = (
        _text("Toast", "Burnt.", LEFT_PATH) if named_by == "a path it left"
        else _text(WRONG_CASE[2:-2], "Burnt.")
    )
    shopping = _text("Shopping", f"Buy {WRONG_CASE}.")
    _save(root, {OLD: BUTTER, f"{NOTES}/Toast.md": toast, LINKER: shopping})

    assert _links(root) == []
    preview, result = _move(root)

    assert preview["referrers"] == []
    assert result["wikilinks_updated"] == 0
    assert _bytes(root, LINKER) == shopping


def test_two_pages_that_differ_only_in_case_each_keep_their_own_links(tmp_path: Path) -> None:
    """Control, in file mode alone: the store refuses the second page."""
    root = tmp_path / "file-vault"
    init_vault(root)
    third = "[[Knowledge Base/Notes/FOOD/Butter]]"
    _save(root, {OLD: BUTTER, LINKER: _text("Shopping", f"Buy {WRONG_CASE}, [[{OLD[:-3]}]] and {third}.")})
    # A person's own editor made the second folder; no writer of the vault would.
    twin = root / NOTES / "food" / "Butter.md"
    twin.parent.mkdir()
    twin.write_text(_text("Peanut butter", "Ground."), encoding="utf-8")

    assert _links(root) == [(LINKER, OLD[:-3])]
    assert _links(root, f"{NOTES}/food/Butter.md") == [(LINKER, WRONG_CASE[2:-2])]
    _move(root)

    assert _bytes(root, LINKER) == _text("Shopping", f"Buy {WRONG_CASE}, {RIGHT} and {third}.")


def test_a_folder_move_repoints_the_links_of_every_page_and_its_undo_restores_them(root: Path) -> None:
    names = ("Butter", "Cream")
    pages = {
        **{f"{NOTES}/Food/{name}.md": BUTTER.replace("Butter", name).replace("7c11", f"7c1{at}")
           for at, name in enumerate(names)},
        LINKER: _text("Shopping", "Buy [[Notes/food/Butter|fat]] and [[Knowledge Base/Notes/FOOD/cream#Fresh]]."),
        EVIDENCE: _text("Tasting", f"Compared with {WRONG_CASE}."),
    }
    _save(root, pages)
    moves = [
        {"step_id": f"move-{name}", "kind": "move",
         "args": {"old_path": f"{NOTES}/Food/{name}.md", "new_path": f"{NOTES}/Kitchen/{name}.md"}}
        for name in names
    ]
    repoint = {"step_id": "repoint", "kind": "repoint-links", "args": {}}

    def finish(result: dict, plan: dict) -> str:
        while result["phase"] in {"executing", "compensating"}:
            result = curation.resume(root, run_id=run["run_id"], plan_id=plan["plan_id"])
        return result["phase"]

    run = curation.propose(root, {"version": 1, "title": "Rehome", "steps": [*moves, repoint]})
    approval = {"run_id": run["run_id"], "why": "Approved."}
    applied = curation.apply(
        root, plan_id=run["plan_id"], expected_plan_fingerprint=run["plan_fingerprint"], **approval
    )
    assert finish(applied, run) == "completed"

    assert _bytes(root, LINKER) == _text(
        "Shopping", "Buy [[Notes/Kitchen/Butter|fat]] and [[Knowledge Base/Notes/Kitchen/Cream#Fresh]]."
    )
    assert _bytes(root, EVIDENCE) == _text("Tasting", f"Compared with {RIGHT}.")

    undo = curation.propose_compensation(root, run_id=run["run_id"])
    undone = curation.apply_compensation(
        root, plan_id=undo["plan_id"], expected_plan_fingerprint=undo["plan_fingerprint"], **approval
    )
    assert finish(undone, undo) == "compensated"
    assert {rel: _bytes(root, rel) for rel in pages} == pages


def test_the_undo_of_a_move_leaves_every_link_naming_the_page(root: Path) -> None:
    tasting = _text("Tasting", f"Compared with {WRONG_CASE}.")
    _save(root, {OLD: BUTTER, LINKER: _text("Shopping", f"Buy {WRONG_CASE}."), EVIDENCE: tasting})
    _move(root, record_repoints=True)
    assert _bytes(root, EVIDENCE) != tasting

    move_file.move_file(root, old_path=NEW, new_path=OLD, undo_lineage=True)

    # An ordinary page gets the path as spelled; an append-only page gets its recorded bytes back.
    assert _bytes(root, LINKER) == _text("Shopping", f"Buy [[{OLD[:-3]}]].")
    assert _bytes(root, EVIDENCE) == tasting
    assert sorted(_links(root)) == [(EVIDENCE, WRONG_CASE[2:-2]), (LINKER, OLD[:-3])]


def test_the_inbound_lists_of_a_page_show_the_link(root: Path) -> None:
    _save(root, {OLD: BUTTER, LINKER: _text("Shopping", f"Buy {WRONG_CASE} and [[Notes/Food/Butter]].")})
    _seen(root)

    assert sorted(_links(root)) == [(LINKER, WRONG_CASE[2:-2]), (LINKER, "Notes/Food/Butter")]
    assert list_inbound_links.list_inbound_links(root, target=OLD).count == 2
    # A read request borrows the index and the resolver that the look-ups above left.
    assert len(link_summary.link_summary(root, OLD, "")["inbound"]) == 2


def _seen(root: Path) -> None:
    """The file registry holds the vault as it is, as the running watcher keeps it."""
    freshness.seed(root, "vault", [
        (str(path), freshness.stat_signature(path)) for path in vault_module.walk_vault_md(root)
    ])


def test_a_display_read_without_a_resident_resolver_says_unknown(tmp_path: Path) -> None:
    """File mode: it does not build the resolver, and it does not answer that nothing links."""
    root = tmp_path / "file-vault"
    init_vault(root)
    _save(root, {OLD: BUTTER, LINKER: _text("Shopping", f"Buy {WRONG_CASE}.")})
    _seen(root)
    vault_module.find_inbound_wikilinks_many(root, [LINKER])  # the index is resident, the resolver is not
    find_module._RESOLVER_CACHE.pop(root, None)

    assert vault_module.cached_inbound_wikilinks(root, OLD) is None
    assert vault_module.cached_inbound_wikilinks(root, LINKER) == []


def test_a_removed_line_counts_the_pages_that_link_to_it_this_way(root: Path) -> None:
    line = "- [fact] It keeps for a month. ^keeps\n"
    own = f"See [[{WRONG_CASE[2:-2]}#^keeps]].\n"
    _save(root, {OLD: BUTTER + line + own, LINKER: _text("Shopping", f"It keeps: [[{WRONG_CASE[2:-2]}#^keeps]].")})
    home = semantic_units.parse_semantic_units(_bytes(root, OLD), path=OLD)

    pages, total = unit_references.visible_referrers(root, OLD, home, home.units, after_text=BUTTER + own, limit=5)

    assert (sorted(page["path"] for page in pages), total) == ([OLD, LINKER], 2)


def test_a_file_the_store_has_not_read_counts_by_the_same_rule(served: Path) -> None:
    _save(served, {OLD: BUTTER})
    stray = served / "Inbox" / "stray.md"
    stray.parent.mkdir(exist_ok=True)
    stray.write_text(f"Buy {WRONG_CASE}.\n", encoding="utf-8")

    check = store_targets.inbound_links(served, [OLD])[OLD]

    assert [link.path for link in (*check.links, *check.unimported)] == ["Inbox/stray.md"]


def test_a_move_without_such_a_link_answers_as_before(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: the exact fields and bytes, and no name is resolved for it."""
    _save(root, {OLD: BUTTER, LINKER: _text("Shopping", f"Buy [[{OLD[:-3]}]] and [[butter]].")})

    def resolved(*_arguments, **_options):
        raise AssertionError("a name was resolved though no link differs in case")

    monkeypatch.setattr(vault_module, "_store_case_names", resolved, raising=False)
    preview, result = _move(root)

    common = ["old_path", "new_path", "wikilinks_updated", "path_mentions_updated", "files_touched", "warnings",
              "semantic", "index"]
    rows = ["store_rows"] if "store_rows" in preview else []
    assert list(preview) == [*common, "referrers", "preview_digest", *rows]
    assert list(result) == common
    assert preview["referrers"] == [{"path": LINKER, "outcome": move_file.REWRITTEN}]
    assert _bytes(root, LINKER) == _text("Shopping", f"Buy {RIGHT} and [[butter]].")


def test_a_patched_file_index_forgets_and_learns_the_spellings() -> None:
    """The folded keys follow an edit in place, not only a rebuild."""
    data = vault_module._InboundIndexData(buckets={}, stem_counts={}, sources={})

    def edit(text: str) -> None:
        data.apply(vault_module._InboundEdit(
            reread={LINKER: vault_module.inbound_rows(LINKER, text)[1]}, gone=frozenset(), applied={},
            source_hashes={LINKER: ""},
        ))

    edit(f"{WRONG_CASE} [[Knowledge Base/Notes/FOOD/Butter]] [[butter]]")
    assert data.folded == {
        OLD[:-3].casefold(): {"Knowledge Base/Notes/food/Butter", "Knowledge Base/Notes/FOOD/Butter"}
    }
    edit("[[Knowledge Base/Notes/FOOD/Butter]]")
    assert data.folded == {OLD[:-3].casefold(): {"Knowledge Base/Notes/FOOD/Butter"}}
    edit("no link")
    assert data.folded == {}


def _look_up(keys: set[str], paths: list[str]) -> tuple[set[str], int]:
    """What the ordered look-up finds for `paths` among `keys`, and its number of seeks."""
    ordered, seeks = sorted(keys), 0

    def seek(bound: str) -> str | None:
        nonlocal seeks
        seeks += 1
        at = bisect.bisect_left(ordered, bound)
        return ordered[at] if at < len(ordered) else None

    spell = vault_module._path_speller(seek)
    return {key for path in paths for key in spell(path)}, seeks


def test_the_ordered_look_up_finds_every_spelling_in_seeks_that_do_not_grow_with_the_index() -> None:
    path = "Aß/bς"
    spellings = {"".join(chars) for chars in itertools.product("Aa", "ßẞ", "/", "Bb", "Σσς")}
    near = {"A", "a", "Aß", "Aß/", "Aß/b", "Aß/bςx", "ASS/BΣ", "a/b", "zz", "Aß/c", "aẞ/B", "\U0001f9c8"}
    for held in (set(), spellings, set(itertools.islice(sorted(spellings), 0, None, 3)), {path}):
        assert _look_up(held | near, [path])[0] == held

    few = _look_up({path} | near, [path])[1]
    many = _look_up({path} | near | {f"Aß/k{n}" for n in range(5000)} | {f"m{n}" for n in range(5000)}, [path])[1]
    assert many <= few + 2


def test_the_pages_of_one_folder_share_the_seeks_of_its_name() -> None:
    folder = "Knowledge Base/Notes/A long folder name/With another below"
    paths = [f"{folder}/{n:04}" for n in range(200)]
    keys = {*paths, *(path.lower() for path in paths[::50])}

    found, seeks = _look_up(keys, paths)
    one = _look_up(keys, paths[:1])[1]

    assert found == keys
    # Each page seeks its own name under each of the two spellings of the folder that the index holds.
    assert seeks <= one + 200 * 2 * 3


# ---------------- one decision, in the caller's view ----------------

SHORT_RIGHT = "[[Notes/Kitchen/Butter]]"
#: A withheld page that takes the name of `SHORT` from the page for the owner: by its title, or by the end of its path.
RIVALS = {
    "title": {f"{egress_suite.WITHHELD_DIR}/plan.md": _text("Notes/food/Butter", "Withheld words.")},
    "path": {f"{egress_suite.WITHHELD_DIR}/Notes/Food/Butter.md": _text("Plan", "Withheld words.")},
    "left path": {f"{egress_suite.WITHHELD_DIR}/plan.md": _text("Plan", "Withheld words.", LEFT_PATH)},
}
VISIBLE_LINKERS = {
    LINKER: _text("Shopping", f"Buy {SHORT}."),
    EVIDENCE: _text("Tasting", f"Compared with {SHORT}."),
}


def _with_and_without(tmp_path: Path, rival: str, pages: dict[str, str]) -> dict[str, Path]:
    vaults = {
        name: egress_suite._materialize(tmp_path / name / "vault", {**pages, **extra}, "external")
        for name, extra in (("with", RIVALS[rival]), ("without", {}))
    }
    for vault_root in vaults.values():
        memory_refs.ReferenceIndex(vault_root).rebuild_all()
        if _vault_backend._BACKEND.get() != "store":
            # A first call only starts the build of the search index, and warns until the build ends. Built
            # here, the index is current in both vaults, so no reply depends on when a build ends.
            with library_scope():
                assert lexstore.ensure_fresh(vault_root)
    return vaults


def _said(answer: dict) -> str:
    return egress_suite._VOLATILE_TEXT.sub("<v>", egress_suite._text(
        {key: value for key, value in answer.items() if key != "request_id"}
    ))


def _restricted(vault_root: Path, command: str, **arguments) -> dict:
    return egress_suite._call(vault_root, egress_suite._writer("external"), command, **arguments)


@pytest.mark.usefixtures("granted_writer", "backend")
@pytest.mark.parametrize("linkers", [(LINKER,), (LINKER, EVIDENCE)], ids=["ordinary", "and append-only"])
@pytest.mark.parametrize("rival", sorted(RIVALS))
def test_a_withheld_page_that_holds_the_name_changes_nothing_in_a_restricted_move(
    tmp_path: Path, rival: str, linkers: tuple[str, ...],
) -> None:
    """The look-up leaves the withheld page out, so the preview, the commit and the bytes must do so too."""
    vaults = _with_and_without(tmp_path, rival, {OLD: BUTTER, **{rel: VISIBLE_LINKERS[rel] for rel in linkers}})
    arguments = {"operation": "move", "old_path": OLD, "new_path": NEW}

    previews = {name: _restricted(root, "manage_memory_file", validate_only=True, **arguments)
                for name, root in vaults.items()}
    assert {row["path"]: row["outcome"] for row in previews["with"]["referrers"]} == {
        rel: move_file.REPOINTED if rel == EVIDENCE else move_file.REWRITTEN for rel in linkers
    }
    assert path_mentions.NOT_CHECKED not in _said(previews["without"])
    assert _said(previews["with"]) == _said(previews["without"])
    results = {
        name: _restricted(root, "manage_memory_file", preview_digest=previews[name]["preview_digest"], **arguments)
        for name, root in vaults.items()
    }

    assert "__error__" not in results["with"], results["with"]
    assert path_mentions.NOT_CHECKED not in _said(results["without"])
    assert _said(results["with"]) == _said(results["without"])
    for root in vaults.values():
        assert {rel: _bytes(root, rel) for rel in linkers} == {
            rel: VISIBLE_LINKERS[rel].replace(SHORT, SHORT_RIGHT) for rel in linkers
        }


@pytest.mark.usefixtures("granted_writer", "backend")
@pytest.mark.parametrize("rival", sorted(RIVALS))
def test_a_restricted_delete_counts_the_link_whatever_page_is_withheld(tmp_path: Path, rival: str) -> None:
    vaults = _with_and_without(tmp_path, rival, {OLD: BUTTER, LINKER: VISIBLE_LINKERS[LINKER]})

    answers = {name: _restricted(root, "manage_memory_file", operation="delete", path=OLD, confirm=True)
               for name, root in vaults.items()}

    assert "INBOUND_LINKS" in answers["without"].get("message", ""), answers["without"]
    assert _said(answers["with"]) == _said(answers["without"])


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("bound", [False, True], ids=["preview", "commit"])
@pytest.mark.parametrize("backend", ["store"], indirect=True)
def test_an_unread_file_counts_for_a_restricted_caller_whatever_page_is_withheld(
    tmp_path: Path, backend: None, bound: bool,
) -> None:
    counts = {}
    for name, root in _with_and_without(tmp_path, "title", {OLD: BUTTER, LINKER: VISIBLE_LINKERS[LINKER]}).items():
        stray = root / "Inbox" / "stray.md"
        stray.parent.mkdir(exist_ok=True)
        stray.write_text(f"Buy {SHORT}.\n", encoding="utf-8")
        with (
            _vault_backend.backend_writer(root) if bound else contextlib.nullcontext(),
            request_scope(egress_suite._writer("external")),
        ):
            checks = store_targets.inbound_links(root, [OLD], governed=True)
            counts[name] = sorted(link.path for link in store_targets.visible_links(root, checks)[OLD])

    assert counts["with"] == counts["without"]
    assert LINKER in counts["with"]


@pytest.mark.usefixtures("granted_writer", "backend")
@pytest.mark.parametrize("rival", sorted(RIVALS))
def test_a_restricted_repoint_step_seals_the_same_pages_whatever_page_is_withheld(tmp_path: Path, rival: str) -> None:
    sealed = {}
    for name, root in _with_and_without(tmp_path, rival, {OLD: BUTTER, **VISIBLE_LINKERS}).items():
        egress_suite._reset()
        with request_scope(egress_suite._writer("external")):
            sealed[name] = repoint_links.prepare(root, [(OLD, NEW)], {NEW: BUTTER})

    assert {row["path"]: row["outcome"] for row in sealed["with"]["referrers"]} == {
        LINKER: move_file.REWRITTEN, EVIDENCE: move_file.REPOINTED,
    }
    assert sealed["with"] == sealed["without"]


def test_the_owner_still_leaves_a_link_that_names_a_page_withheld_from_others(tmp_path: Path) -> None:
    """Control, in file mode: the owner sees every page, so the link names the other page."""
    root = _with_and_without(tmp_path, "title", {OLD: BUTTER, LINKER: VISIBLE_LINKERS[LINKER]})["with"]

    egress_suite._call(root, None, "manage_memory_file", operation="move", old_path=OLD, new_path=NEW)

    assert _bytes(root, LINKER) == VISIBLE_LINKERS[LINKER]


def test_a_withheld_link_leaves_a_restricted_readers_inbound_list_empty_not_unknown(tmp_path: Path) -> None:
    """File mode, with the index resident and the resolver not."""
    root = tmp_path / "file-vault"
    init_vault(root)
    hidden = f"{egress_suite.WITHHELD_DIR}/diary.md"
    _save(root, {OLD: BUTTER.replace("Churned.", f"See {SHORT}."), hidden: _text("Diary", f"I ate {WRONG_CASE}.")})
    _seen(root)
    vault_module.find_inbound_wikilinks_many(root, [LINKER])
    find_module._RESOLVER_CACHE.pop(root, None)

    assert vault_module.cached_inbound_wikilinks(root, OLD, visible=lambda rel: rel != hidden) == []
    assert vault_module.cached_inbound_wikilinks(root, OLD) is None


def test_a_kept_link_in_another_letter_case_is_reported_as_dangling(
    root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lineage resolves the exact old path, and an earlier path that is spelled this way, but no other spelling."""
    exact, earlier = f"{NOTES}/Exact.md", f"{NOTES}/Earlier.md"
    butter = BUTTER.replace("type: note\n", "type: note\nmoved_from:\n- path: Knowledge Base/Notes/FOOD/Butter.md\n")
    _save(root, {
        OLD: butter, LINKER: _text("Shopping", f"Buy {SHORT}."), exact: _text("Exact", f"Buy [[{OLD[:-3]}]]."),
        earlier: _text("Earlier", "Buy [[Notes/FOOD/Butter]]."),
    })
    wanted = {LINKER: move_file.KEPT_DANGLING, exact: move_file.KEPT, earlier: move_file.KEPT}
    monkeypatch.setattr(connector_boundary, "effect_admission", lambda _root: lambda rel: rel not in wanted)

    move = move_file.move_file(root, old_path=OLD, new_path=NEW, preview=True).as_dict()["referrers"]
    step = repoint_links.prepare(root, [(OLD, NEW)], {NEW: butter})["referrers"]

    assert {row["path"]: row["outcome"] for row in move} == wanted
    assert {row["path"]: row["outcome"] for row in step} == wanted


@pytest.mark.parametrize("rivals", [
    {f"{NOTES}/{name}.md": _text("Notes/food/Butter", "Another.") for name in ("One", "Two")},
    {f"{NOTES}/{name}/Notes/Food/Butter.md": _text(name, "Another.") for name in ("One", "Two")},
    {f"{NOTES}/One.md": _text("Notes/food/Butter", "Another.")},
], ids=["two titles", "two path ends", "one title"])
def test_an_undo_restores_the_recorded_bytes_whatever_page_took_the_name_since(
    root: Path, rivals: dict[str, str],
) -> None:
    """The record proves the bytes, so the undo judges no name anew, as the undo of a curation plan does not."""
    tasting = _text("Tasting", f"Compared with {SHORT}.")
    _save(root, {OLD: BUTTER, EVIDENCE: tasting})
    _move(root, record_repoints=True)
    _save(root, rivals)

    move_file.move_file(root, old_path=NEW, new_path=OLD, undo_lineage=True)

    assert _bytes(root, EVIDENCE) == tasting


@pytest.mark.usefixtures("granted_writer", "backend")
@pytest.mark.parametrize("rival", sorted(RIVALS))
def test_the_owner_undoes_a_restricted_move_while_a_withheld_page_holds_the_name(tmp_path: Path, rival: str) -> None:
    """The mover could not see the page that takes the name for the owner."""
    root = _with_and_without(tmp_path, rival, {OLD: BUTTER, **VISIBLE_LINKERS})["with"]
    with _vault_backend.backend_writer(root), request_scope(egress_suite._writer("external")):
        _move(root, record_repoints=True)
    assert _bytes(root, EVIDENCE) == VISIBLE_LINKERS[EVIDENCE].replace(SHORT, SHORT_RIGHT)

    egress_suite._reset()
    with _vault_backend.backend_writer(root), library_scope():
        move_file.move_file(root, old_path=NEW, new_path=OLD, undo_lineage=True)

    assert _bytes(root, EVIDENCE) == VISIBLE_LINKERS[EVIDENCE]


# ---------------- the store's rows ----------------


def test_the_name_of_a_link_is_decided_from_keyed_reads_alone(
    served: Path, writer, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Neither the paths that other pages left nor the other pages of the same file name are read."""
    others = {f"{NOTES}/{n}/Butter.md": _text(f"Butter {n}", "Other.") for n in range(5)}
    _save(served, {OLD: BUTTER, LINKER: _text("Shopping", f"Buy {SHORT}."), **others})
    asked: list[set[str]] = []
    claims: list[int] = []
    sources, keyed = vault_module.store_inbound_sources, prior_claims.PriorClaims.__init__
    monkeypatch.setattr(vault_module, "store_inbound_sources",
                        lambda conn, rels: asked.append(set(rels)) or sources(conn, asked[-1]))
    monkeypatch.setattr(prior_claims.PriorClaims, "__init__",
                        lambda self, root, stored, rows, conn=None: claims.append(len(rows)) or keyed(self, root, stored, rows, conn))
    statements: list[str] = []
    with writer.handle.transaction() as tx:
        tx.executemany("INSERT INTO prior_paths(prior_path, path, prior_stem) VALUES (?, ?, ?)",
                       [(f"{NOTES}/Left/{n}.md", LINKER, str(n)) for n in range(50)])
    with store_read.snapshot(served) as view:
        conn = view.connection
        conn.set_trace_callback(statements.append)
        try:
            named = vault_module._store_case_names(conn, [SHORT[2:-2]], None)
            conn.set_trace_callback(None)
            plan = [row[3] for text in statements if text.lstrip().startswith("SELECT")
                    for row in conn.execute(f"EXPLAIN QUERY PLAN {text}")]
        finally:
            conn.set_trace_callback(None)

    assert named == {SHORT[2:-2]: OLD}
    assert asked == [{OLD}]
    assert claims == [0]
    # `r` is the list of keys that the statement itself was given; the queue holds the waiting pages alone.
    walked = {step for step in plan if step.startswith("SCAN") and not step.startswith("SCAN r ")}
    assert walked <= {"SCAN store_derivation_queue"}, plan


def test_a_page_whose_rows_wait_counts_by_its_bytes(served: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The link of a waiting page is found, and a waiting page takes the name by its title or a path it left."""
    _save(served, {OLD: BUTTER})
    monkeypatch.setattr(derivation, "drain", lambda *_arguments, **_options: None)
    _overwrite(served, LINKER, _text("Shopping", f"Buy {SHORT}."))
    assert _links(served) == [(LINKER, SHORT[2:-2])]

    rival = f"{NOTES}/Toast.md"
    for text in (_text("Notes/food/Butter", "Burnt."), _text("Toast", "Burnt.", LEFT_PATH)):
        _overwrite(served, rival, text)
        assert _links(served) == []
    _overwrite(served, rival, _text("Toast", "Burnt."))
    assert _links(served) == [(LINKER, SHORT[2:-2])]
    _overwrite(served, f"{NOTES}/Old/Notes/Food/Butter.md", _text("Old butter", "Rancid."))
    assert _links(served) == []


def test_unread_files_are_read_with_no_store_view_open(served: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _save(served, {OLD: BUTTER})
    stray = served / "Inbox" / "stray.md"
    stray.parent.mkdir(exist_ok=True)
    stray.write_text(f"Buy {SHORT}.\n", encoding="utf-8")
    opened, held, during = store_read.snapshot, [0], []

    @contextlib.contextmanager
    def snapshot(*arguments, **options):
        held[0] += 1
        try:
            with opened(*arguments, **options) as view:
                yield view
        finally:
            held[0] -= 1

    unread = store_targets._unread_links
    monkeypatch.setattr(store_read, "snapshot", snapshot)
    monkeypatch.setattr(store_targets, "_unread_links", lambda *given: during.append(held[0]) or unread(*given))

    check = store_targets.inbound_links(served, [OLD])[OLD]

    assert during == [0]
    assert [link.path for link in (*check.links, *check.unimported)] == ["Inbox/stray.md"]


def test_a_retired_collection_path_never_competes_with_a_stored_page(served: Path, writer) -> None:  # noqa: F811
    """The row of a converted collection answers for its old path, whose folder takes a page in no letter case.

    So no link in another letter case can name both a stored page and a retired row, for any reader.
    """
    (retired,) = writer.connection.execute(
        "SELECT i.view_path FROM items i JOIN collections c USING(collection_id) WHERE c.manifest_path = ? LIMIT 1",
        (WORK,),
    ).fetchone()
    assert conversion.convert(served, WORK, why="Retire the item files")["phase"] == "complete"
    assert aliases.link_target(served, retired.removesuffix(".md")) == retired
    managed, *parts = retired.removesuffix(".md").split("/")

    for at in range(len(parts)):
        page = "/".join([managed, *parts[:at], parts[at].upper(), *parts[at + 1:]]) + ".md"
        change = write.StoreChange(write.Origin.OUTSIDE_EDITOR, "a rival", puts=(write.PagePut(page, b"# Rival\n"),))
        with pytest.raises(OpError, match="VAULT_STORE_NOT_OWNED"):
            write.commit(writer, change)


def test_a_captures_note_that_moves_with_its_original_repoints_both(root: Path) -> None:
    """The note's own link and an ordinary page's links follow, each to the file that it names."""
    folder = "Knowledge Base/Sources/Articles"
    original, note = f"{folder}/report.md", f"{folder}/report-notes.md"
    body = "The kept words.\n"
    digest = hashlib.sha256(body.encode()).hexdigest()
    binding = f"evidence_file: {original}\nbinary_sha256: {digest}\nbinary_size: {len(body)}\n"
    links = "[[Sources/articles/report]] and [[Sources/articles/report-notes]]"
    _save(root, {original: body, note: _text("Report", "About it.", IDENTITY + binding),
                 LINKER: _text("Shopping", f"See {links}.")})
    assert move_file._paired_artifact(root, note, None if root.name == "file-vault" else
                                      lambda rel: store_targets.holds(root, rel)) == (note, original)

    _preview, result = _move(root, note, f"{folder}/Kept/report-notes.md")

    assert result["wikilinks_updated"] == 2
    assert _bytes(root, LINKER) == _text("Shopping", f"See {links.replace('articles', 'Articles/Kept')}.")

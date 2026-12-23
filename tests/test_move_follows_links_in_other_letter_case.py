"""A move follows a link that spells the page's path in another letter case.

Such a link resolves to the page by the resolver's last step, so it is an inbound link like an exact
one. Each test runs in file mode and in store mode where both can hold its pages.
"""

from __future__ import annotations

import bisect
import itertools
import json
from collections.abc import Iterator
from pathlib import Path

import _vault_backend
import pytest
import test_derived_identifier_egress as egress_suite
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (  # noqa: F401  (the store-mode vault)
    _lease_environment,
    vault,
)

from evermatter import (
    curation,
    freshness,
    link_summary,
    list_inbound_links,
    memory_refs,
    move_file,
    prior_claims,
    semantic_units,
    unit_references,
)
from evermatter import find as find_module
from evermatter import vault as vault_module
from evermatter.init import init_vault
from evermatter.vault_store import derivation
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

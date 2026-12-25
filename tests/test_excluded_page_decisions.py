"""Each decision about one page treats an excluded page as a page that a rule withholds.

The caller is restricted. The two ways to hide the page must agree with an absent page wherever the
function can tell.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from _hidden_by import hidden_by as hidden_by
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_derived_identifier_egress import (
    KB,
    NOTES,
    WITHHELD_DIR,
    _call,
    _materialize,
    _page,
    _principal,
    _reset,
    _text,
)
from test_governance_egress import _hit

from evermatter import (
    deferred_write_advisory,
    duplicates,
    lexstore,
    working_set_index,
    working_set_runtime,
)
from evermatter.governance import egress
from evermatter.governance.principal import effective_principal, owner_principal, request_scope
from evermatter.published_admission import admission_of
from evermatter.vault_store import read as store_read

OPEN, HIDDEN, ABSENT = f"{NOTES}/open.md", f"{WITHHELD_DIR}/plan.md", f"{WITHHELD_DIR}/none.md"


def _asked(keep: Callable[[str], bool] | None, path: str) -> bool:
    return keep is None or keep(path)


def _decided(vault: Path, path: str, *, kept: bool) -> bool:
    keep = egress.restricted_release_filter(vault)
    return keep is None or path in egress.admitted(keep, [path], kept=kept)


def _in_a_batch(vault: Path, path: str) -> bool:
    """A request to a store decides a set of pages by their stored scopes, and by its own look at `_access.yaml`."""
    with store_read.request_snapshot(vault):
        return _decided(vault, path, kept=False)


#: Whether the caller of this context gets the page, by each function that a reader asks.
DECISIONS: dict[str, Callable[[Path, str], bool]] = {
    "release_level_for": lambda vault, path: (
        (egress.release_level_for(vault, path) or 0) >= egress.RELEASE_FLOOR
    ),
    "release_level_for_path_only": lambda vault, path: (
        egress.release_level_for_path_only(vault, path) >= egress.RELEASE_FLOOR
    ),
    "the level without the bytes": lambda vault, path: (
        egress._release_level_for_path_only_snapshot(vault, path, resolve_bytes=False)
        >= egress.RELEASE_FLOOR
    ),
    "release_allows_download": egress.release_allows_download,
    "release_download_filter": lambda vault, path: egress.release_download_filter(vault)(path),
    "page_visibility": lambda vault, path: (
        egress.page_visibility(vault, path) is egress.PageVisibility.VISIBLE
    ),
    "quick_page_visible": egress.quick_page_visible,
    "page_release_filter": lambda vault, path: _asked(egress.page_release_filter(vault), path),
    "release_walk_filter": lambda vault, path: _asked(egress.release_walk_filter(vault), path),
    "a set of the walk filter": lambda vault, path: _decided(vault, path, kept=False),
    "a kept set of the walk filter": lambda vault, path: _decided(vault, path, kept=True),
    "a set of the walk filter in a request": _in_a_batch,
    "path_levels": lambda vault, path: (
        egress.path_levels(vault, egress.release_basis(vault), [path])[path] >= egress.RELEASE_FLOOR
    ),
    "full_release_among": lambda vault, path: path in egress.full_release_among(vault, [path]),
    "pointer_release": lambda vault, path: egress.pointer_release(vault)(path, None),
    "annotate_hits": lambda vault, path: bool(egress.annotate_hits(vault, [_hit(path)]).hits),
    "classify_units": lambda vault, path: (
        egress.classify_units(vault, [{"ref": path, "provenance": {"path": path}}])
        == [egress.UNIT_KEPT]
    ),
    "filter_withheld_entries": lambda vault, path: bool(
        egress.filter_withheld_entries(vault, {"items": [{"path": path}]})["items"]
    ),
    "duplicates.withheld": lambda vault, path: not duplicates.withheld(vault, path),
    "the target of a late advisory": deferred_write_advisory._path_authority_allows,
    "preview_may_materialize": lambda vault, path: egress.preview_may_materialize(
        vault, path, effective_principal()
    ),
}


#: These read the page or its level, and a page in an excluded folder is gone for the owner too.
READERS = {
    "duplicates.withheld",
    "full_release_among",
    "preview_may_materialize",
    "release_allows_download",
    "release_download_filter",
    "release_level_for",
}


def _shown(vault: Path, who, path: str) -> set[str]:
    _reset()
    with request_scope(who):
        return {name for name, decide in DECISIONS.items() if decide(vault, path)}


def _verdict_on_a_link(vault: Path, path: str) -> str:
    _reset()
    with request_scope(_principal("external")):
        return egress.direct_text_references_verdict(vault, f"See [[{path.removesuffix('.md')}]].")


def _refused_successor(vault: Path, path: str) -> frozenset[str]:
    """The names that the search results drop, where a hit names the page as its successor."""
    _reset()
    hit = replace(_hit(OPEN), superseded_by=[f"[[{path.removesuffix('.md')}]]"])
    with request_scope(_principal("external")):
        return egress.annotate_hits(vault, [hit]).withheld_paths


def test_every_decision_withholds_a_hidden_page_from_a_restricted_caller(
    tmp_path: Path, hidden_by: str
) -> None:
    page = _page("Plan", "Marmalade notes.", type="insight")
    vault = _materialize(tmp_path / "vault", {OPEN: page, HIDDEN: page}, "external")

    assert _shown(vault, _principal("external"), HIDDEN) == set()
    assert _shown(vault, _principal("external"), OPEN) == set(DECISIONS)
    # A rule changes no answer of the unrestricted owner.
    for_owner = set(DECISIONS) - (READERS if hidden_by == "excluded" else set())
    assert _shown(vault, owner_principal(), HIDDEN) == for_owner
    assert (
        _verdict_on_a_link(vault, HIDDEN)
        == _verdict_on_a_link(vault, ABSENT)
        == egress.TEXT_REFUSED
    )
    assert _refused_successor(vault, HIDDEN) == {HIDDEN}

    if hidden_by == "excluded":  # Without a rule, only `_access.yaml` hides a page.
        for part in ("scopes", "rules"):
            shutil.rmtree(vault / KB / "_Governance" / part)
        # No reader of a vault without rules marks a name or drops an entry, for an absent page
        # either.
        named = {"classify_units", "filter_withheld_entries"}
        assert _shown(vault, _principal("external"), HIDDEN) == named
        assert _shown(vault, _principal("external"), OPEN) == set(DECISIONS)
        assert _shown(vault, owner_principal(), HIDDEN) == for_owner
        assert (
            _verdict_on_a_link(vault, HIDDEN)
            == _verdict_on_a_link(vault, ABSENT)
            == egress.TEXT_RELEASED
        )
        assert _refused_successor(vault, HIDDEN) == _refused_successor(vault, ABSENT) == set()


@pytest.mark.parametrize("hidden_by", ["rule"], indirect=True)  # The test writes `_access.yaml`.
def test_the_key_of_a_kept_verdict_names_the_access_file_that_withholds_a_page(
    tmp_path: Path,
) -> None:
    page = _page("Plan", "Marmalade notes.", type="insight")
    vault = _materialize(tmp_path / "vault", {OPEN: page, HIDDEN: page}, "external")
    access_file = vault / KB / "_access.yaml"

    def keys(who) -> list:
        _reset()
        with request_scope(who):
            filters = egress.content_admission(vault, who), egress.restricted_release_filter(vault)
            return [admission_of(keep).identity() for keep in filters if keep is not None]

    def with_entry(who, folder: str) -> list:
        access_file.write_text(f"excluded:\n  - {folder}\n", encoding="utf-8")
        return keys(who)

    external, owner = _principal("external"), owner_principal()
    plain = keys(external), keys(owner)
    assert None not in (*plain[0], *plain[1])
    # Each entry gives each filter of a restricted caller a key of its own.
    assert len(plain[0]) == 2
    for keys_of_one_filter in zip(
        plain[0], with_entry(external, "Notes/Withheld"), with_entry(external, "Notes"), strict=True
    ):
        assert len(set(keys_of_one_filter)) == 3
    assert keys(owner) == plain[1]
    access_file.unlink()
    assert keys(external) == plain[0]


@pytest.mark.parametrize("packet", ["maps", "anchors"])
@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The guard reads the packet, not the backend.
def test_a_recall_keeps_an_item_whose_text_names_an_excluded_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, packet: str
) -> None:
    """In a vault with rules too: an item that goes, or a line of it, would tell that the named page exists."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", packet)
    link = HIDDEN.removeprefix(f"{KB}/")
    files = {
        f"{NOTES}/harbour crane.md": _page("Harbour crane beside [[plan]]", "- [fact] The crane lifts oak. ^c-1", type="hub"),
        f"{NOTES}/oak ledge.md": _page(f"Oak ledge by [[{link}]]", "- [fact] The ledge is dry. ^o-1", type="hub"),
        f"{NOTES}/quay board.md": _page("Quay board", f"- [decision] The tally is in [[{HIDDEN}]]. ^q-1", type="hub"),
    }
    vaults = [tmp_path / name / "vault" for name in ("there", "gone")]
    for vault, held in zip(vaults, ({HIDDEN: _page("Plan", "- [fact] Marmalade. ^s-1", type="insight")}, {}), strict=True):
        _materialize(vault, files | held, "external", f"{NOTES}/Nowhere/**".removeprefix(f"{KB}/"))
        (vault / KB / "_access.yaml").write_text(f"excluded:\n  - {Path(link).parent.as_posix()}\n", encoding="utf-8")
        lexstore.ensure_fresh(vault)
        working_set_index.WorkingSetIndex(vault).rebuild()
        working_set_runtime.reset_caches_for_tests()
    answers = []
    for vault in vaults:
        told = {
            turn: _call(vault, _principal("external"), "activate_context", turn=turn)
            for turn in ("Tell me about the harbour crane", "Tell me about the oak ledge", "What about the quay board?")
        }
        answers.append({turn: _text({key: answer.get(key) for key in ("map", "turn_slice", "anchors", "units", "limits")})
                        for turn, answer in told.items()})
    assert answers[0] == answers[1]
    assert "crane" in answers[0]["Tell me about the harbour crane"].casefold()
    assert "Marmalade" not in "".join(answers[0].values())


def test_a_file_or_folder_shows_beside_a_hidden_page_of_its_name(tmp_path: Path) -> None:
    """A list that left it out would tell a caller who can name a folder which pages are hidden beside it."""
    shelf = f"{NOTES}/Shelf"
    page = _page("Shelf", "Marmalade notes.", type="insight")
    base = {
        OPEN: page, f"{shelf}/photo.jpg": "photo", f"{shelf}/data.csv": "a,b\n1,2\n", f"{shelf}/box/mine.md": page,
    }
    hidden = {f"{shelf}/{name}.md": page for name in ("photo.jpg", "data.csv", "box")}
    hidden[f"{NOTES}/Lone/plan.md"] = page  # The other vault has no such folder, so none may be named or counted here.
    scope = ",".join(path.removeprefix(f"{KB}/") for path in hidden)
    with_pages, without = (
        _materialize(tmp_path / name / "vault", pages, "external", scope)
        for name, pages in (("A", {**base, **hidden}), ("B", base))
    )
    questions = [
        ("manage_memory_file", {"operation": "list", "path": shelf}),
        ("manage_memory_file", {"operation": "list", "path": shelf, "recursive": True}),
        ("browse_memory", {"path": shelf}),
        ("browse_memory", {"path": NOTES}),
        ("overview", {}),
        ("query_data", {"path": f"{shelf}/data.csv"}),
        ("read_media", {"path": f"{shelf}/photo.jpg"}),
        ("process_media", {"operation": "status", "path": f"{shelf}/photo.jpg"}),
    ]

    def answers(vault: Path) -> dict[str, str]:
        return {f"{command} {asked}": _text(_call(vault, _principal("external"), command, **asked)) for command, asked in questions}

    one, two = answers(with_pages), answers(without)
    assert {asked: (one[asked][:600], two[asked][:600]) for asked in one if one[asked] != two[asked]} == {}
    assert '"results": []' not in one[next(asked for asked in one if asked.startswith("process_media"))]
    listed = next(iter(one.values()))
    assert all(name in listed for name in ("photo.jpg", "data.csv", "box")), listed

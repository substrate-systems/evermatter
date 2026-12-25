"""`files.move` with `merged_into` joins two pages in one commit, and a move out of the archive parts them again.

OpenSpec merge-two-pages-in-one-call, tasks A.9 and A.10, with page files and with the vault store. What the two
texts become has its own module (`test_page_merge_texts`); here is what the call does to a vault and what it refuses.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from _vault_backend import backend_writer, page_bytes, write_page
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_derived_identifier_egress import (
    KB,
    NOTES,
    PRINCIPAL_AUDIENCE,
    _call,
    _materialize,
    _page,
    _principal,
    _writer,
)
from test_derived_identifier_egress import granted_writer as granted_writer
from test_sensitivity_lineage import settle_lineage

from evermatter import find as find_module
from evermatter import memory_refs, move_file, page_ids
from evermatter import vault as vault_module
from evermatter.collection_store import connection
from evermatter.collection_store import preview as preview_module
from evermatter.governance import policy as policy_module
from evermatter.governance.principal import library_scope
from evermatter.vault_store import mode, projector, read, rederive, write

PEOPLE = f"{KB}/Entities/People"
KEPT = f"{PEOPLE}/Bryony Vale.md"
MERGED = f"{PEOPLE}/Bryony.md"
ARCHIVED = f"{PEOPLE}/_archive/Bryony.md"
LINKER = f"{NOTES}/Clock repairs.md"
KEPT_ID = "7d8f1c52-0e63-4a1e-9b57-2f6f3f4f8a01"
MERGED_ID = "11111111-2222-4333-8444-555555555555"
OTHER = f"{PEOPLE}/Wren Oakes.md"
OTHER_ID = "00000000-0000-4000-8000-0000000000c2"
FORMS = {
    "reference": memory_refs.memory_ref,
    "bare id": str,
    "short id": lambda identity: page_ids.page_id(identity, "", "a" * 64),
}


def _person(title: str, body: str, identity: str | None = None, **fields: Any) -> str:
    front = {"type": "entity", "entity_type": "person", "status": "active", "title": title}
    if identity is not None:
        front["exomem_id"] = identity
    return _page(title, body, **front, created="2026-05-01", updated="2026-05-01", **fields)


PAGES = {
    KEPT: _person("Bryony Vale", "She repairs clocks.", KEPT_ID),
    MERGED: _person("Bryony", "Met at the harbour fair.", MERGED_ID, aliases=["Bry"]),
    LINKER: _page("Clock repairs", "Ask [[Bryony]] about the tower clock.", type="insight"),
}


def _vault(
    tmp_path: Path, files: dict[str, str] | None = None, *, scope: str = "Notes/Withheld/**", selector: str | None = None,
) -> Path:
    """`scope` holds the globs of the pages that the restricted caller may not read, unless `selector` names them."""
    vault = _materialize(tmp_path / "vault", {**PAGES, **(files or {})}, PRINCIPAL_AUDIENCE, scope)
    if selector is not None:
        rule = policy_module.governance_root(vault) / "scopes" / "withheld.yaml"
        rule.write_text(re.sub(r"(?m)^paths: .*$", selector, rule.read_text(encoding="utf-8")), encoding="utf-8")
    if not mode.store_mode_for_reads(vault):
        memory_refs.ReferenceIndex(vault).rebuild_all()
        return vault
    # The backend fixture leaves out the record of the files as the store wrote them, which production keeps.
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle, handle.transaction() as tx:
        for rel, sha256, size, mtime_ns, revision in tx.execute(
            "SELECT path, sha256, size, mtime_ns, revision FROM store_pages"
        ).fetchall():
            write.record_manifest(tx, rel, sha256, size, mtime_ns, revision)
        if selector is not None:  # The fixture's pages have no lineage yet, as in a store before its first pass.
            tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.REGISTRY_REVISION,))
    if selector is not None:
        _settle(vault)
    return vault


def _settle(vault: Path) -> None:
    """Let the store work out which classes and scopes each page has, as its thread does after a commit."""
    with backend_writer(vault):
        writer = preview_module.bound_writer(vault)
        while rederive.settle(vault, writer) == rederive.ADVANCED:
            pass
        settle_lineage(vault, writer)


def _files(vault: Path) -> dict[str, str]:
    """The text of each page under the two folders that the cases use, by path."""
    if mode.store_mode_for_reads(vault):
        with read.snapshot(vault) as view:
            paths = [row[0] for row in view.connection.execute("SELECT path FROM store_pages ORDER BY path")]
    else:
        paths = sorted(path.relative_to(vault).as_posix() for path in (vault / KB).rglob("*.md"))
    return {path: page_bytes(vault, path).decode() for path in paths if path.startswith((PEOPLE, NOTES))}


def _save(vault: Path, rel: str, text: str) -> None:
    """An edit that somebody made after the vault was built, taken in by the store or by the file index."""
    if mode.store_mode_for_reads(vault):
        write_page(vault, rel, text.encode())
    else:
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text, encoding="utf-8")
        memory_refs.ReferenceIndex(vault).rebuild_all()


def _move(vault: Path, old: str, new: str, *, principal: Any = None, **more: Any) -> Any:
    answer = _call(vault, principal, "manage_memory_file", operation="move", old_path=old, new_path=new, **more)
    if mode.store_mode_for_reads(vault):
        with backend_writer(vault):  # The service writes the files after the commit. A leftover file is a page to it.
            assert not projector.drain(vault, preview_module.bound_writer(vault))
    return answer


def _merge(vault: Path, old: str = MERGED, into: str = KEPT, **more: Any) -> Any:
    folder, _, name = old.rpartition("/")
    return _move(vault, old, more.pop("new", f"{folder}/_archive/{name}"), merged_into=into, **more)


def _undo(vault: Path, old: str = ARCHIVED, new: str = MERGED, **more: Any) -> Any:
    return _move(vault, old, new, **more)


def _done(answer: Any) -> Any:
    assert "__error__" not in answer, answer
    return answer


def _refused(answer: Any, code: str) -> str:
    assert answer.get("__error__") == "ValueError" and answer["message"].startswith(f"{code}: "), answer
    return answer["message"]


def _opened(vault: Path, address: str, principal: Any = None) -> str | None:
    """The page that a read by `address` opens; None when it opens none."""
    return _call(vault, principal, "read_memory", path=address).get("path")


def _id(text: str) -> str:
    identity = memory_refs.read_identity(vault_module.parse_frontmatter(text)[0]).id
    assert identity is not None
    return identity


ADDRESSES = ("Bryony", MERGED, *(form(MERGED_ID) for form in FORMS.values()))


# ---- There and back -----------------------------------------------------------------------------------------


def test_a_merge_leads_every_address_to_the_kept_page_and_its_undo_gives_the_first_bytes_back(tmp_path: Path) -> None:
    """An undo that loses a fact, a field or a line, and a link that opens the other person before or after it."""
    vault = _vault(tmp_path)
    before = _files(vault)

    preview = _done(_merge(vault, validate_only=True))
    assert _files(vault) == before
    assert preview["outcome"].startswith("\u201cBryony\u201d would become part of \u201cBryony Vale\u201d.")
    assert preview["referrers"] == [{"path": LINKER, "outcome": move_file.KEPT}]

    answer = _done(_merge(vault, preview_digest=preview["preview_digest"]))
    merged = _files(vault)
    assert answer["user_summary"].startswith("\u201cBryony\u201d is now part of \u201cBryony Vale\u201d. Nothing was deleted")
    assert ARCHIVED in answer["way_back"] and MERGED in answer["way_back"]
    assert MERGED not in merged and merged[LINKER] == before[LINKER]
    assert "status: archived" in merged[ARCHIVED] and f"[[{KEPT.removesuffix('.md')}|Bryony Vale]]" in merged[ARCHIVED]
    assert {address: _opened(vault, address) for address in ADDRESSES} == dict.fromkeys(ADDRESSES, KEPT)

    # Both pages are lived with in between: a new fact on the kept page, and an edit of the page that links the other.
    fact = "- [fact] She moved to Hull."
    _save(vault, KEPT, merged[KEPT] + f"\n{fact}\n")
    _save(vault, LINKER, before[LINKER] + "\nHe asked [[Bryony]] again.\n")
    back = _done(_undo(vault))

    after = _files(vault)
    assert back["user_summary"].startswith("\u201cBryony\u201d is a page of its own again, apart from \u201cBryony Vale\u201d.")
    assert after[MERGED] == before[MERGED] and ARCHIVED not in after
    assert after[KEPT] == before[KEPT] + f"\n{fact}\n"
    assert {address: _opened(vault, address) for address in ADDRESSES} == dict.fromkeys(ADDRESSES, MERGED)
    with library_scope():
        assert vault_module.normalize_wikilink("Bryony", vault) == (MERGED.removesuffix(".md"), None)


def test_a_page_without_an_id_gets_one_that_still_opens_it_after_the_undo(tmp_path: Path) -> None:
    """A link by an id that the merge gave and the undo then took away, and an edit in the archive that is lost."""
    vault = _vault(tmp_path, {
        KEPT: _person("Bryony Vale", "She repairs clocks."), MERGED: _person("Bryony", "Met at the harbour fair."),
    })
    before = _files(vault)
    _done(_merge(vault))
    merged = _files(vault)
    kept_id, merged_id = (_id(merged[rel]) for rel in (KEPT, ARCHIVED))
    assert _opened(vault, merged_id) == KEPT
    _save(vault, ARCHIVED, merged[ARCHIVED] + "She plays the viola.\n")

    answer = _done(_undo(vault))

    after = _files(vault)
    assert "was edited while it was archived" in answer["user_summary"]
    assert (_opened(vault, kept_id), _opened(vault, merged_id)) == (KEPT, MERGED)
    assert after[KEPT] == memory_refs.add_id_to_markdown(before[KEPT], kept_id)[0]
    assert after[MERGED] == memory_refs.add_id_to_markdown(before[MERGED], merged_id)[0] + "She plays the viola.\n"


@pytest.mark.parametrize("shape", ["a chain", "two into one"])
def test_merges_are_taken_back_latest_first(tmp_path: Path, shape: str) -> None:
    """An earlier merge that is undone under a later one, so that a name or a text stands on two pages or on none."""
    vault = _vault(tmp_path, {OTHER: _person("Wren Oakes", "Sings.", OTHER_ID)})
    before = _files(vault)
    into = OTHER if shape == "a chain" else KEPT
    later = KEPT if shape == "a chain" else OTHER
    _done(_merge(vault))
    first = _files(vault)
    _done(_merge(vault, later, into))
    second = _files(vault)
    # No address takes two steps: the last page holds both entries itself.
    assert {address: _opened(vault, address) for address in ADDRESSES} == dict.fromkeys(ADDRESSES, into)

    refusal = _refused(_undo(vault), "LATER_MERGE")

    name = later.rpartition("/")[2]
    assert f"old_path='{PEOPLE}/_archive/{name}', new_path='{later}'" in refusal
    assert _files(vault) == second
    _done(_undo(vault, f"{PEOPLE}/_archive/{name}", later))
    assert _files(vault) == first
    _done(_undo(vault))
    assert _files(vault) == before


def test_an_archived_page_that_is_gone_stops_its_undo_and_that_of_an_earlier_merge(tmp_path: Path) -> None:
    """An undo that takes the name from the kept page while the page that bore it exists no more."""
    vault = _vault(tmp_path, {OTHER: _person("Wren Oakes", "Sings.", OTHER_ID)})
    _done(_merge(vault))
    _done(_merge(vault, OTHER, KEPT))
    gone = f"{PEOPLE}/_archive/Wren Oakes.md"
    if mode.store_mode_for_reads(vault):
        with backend_writer(vault):
            write.commit(preview_module.bound_writer(vault), write.StoreChange(
                write.Origin.GOVERNED, "test", deletes=(write.PageDelete(gone),),
            ))
    else:
        (vault / gone).unlink()
        memory_refs.ReferenceIndex(vault).rebuild_all()
    before = _files(vault)

    assert "Wren Oakes" in _refused(_undo(vault), "MERGED_PAGE_GONE")
    _refused(_undo(vault, gone, OTHER), "NOT_FOUND")

    assert _files(vault) == before


def test_a_page_whose_place_was_taken_comes_back_under_a_numbered_name(tmp_path: Path) -> None:
    """An undo that fails, or that writes over the page of another person, because a page took the old place."""
    vault = _vault(tmp_path)
    before = _files(vault)
    _done(_merge(vault))
    second = _person("Bryony", "The baker.", OTHER_ID)
    _save(vault, MERGED, second)

    answer = _done(_undo(vault))

    after, numbered = _files(vault), f"{PEOPLE}/Bryony-2.md"
    assert "it is now Bryony-2.md" in answer["user_summary"] and answer["new_path"] == numbered
    assert after[MERGED] == second and "Met at the harbour fair." in after[numbered] and after[KEPT] == before[KEPT]
    assert (_opened(vault, MERGED_ID), _opened(vault, OTHER_ID), _opened(vault, KEPT_ID)) == (numbered, MERGED, KEPT)


def test_two_addresses_of_one_page_change_nothing_and_a_merged_id_names_the_way_back(tmp_path: Path) -> None:
    """A second yes that merges a page into itself, and an undo call by the old id that ends in "not found"."""
    vault = _vault(tmp_path)
    way_back = _done(_merge(vault))["way_back"]
    before = _files(vault)

    for address in (MERGED, memory_refs.memory_ref(MERGED_ID), ARCHIVED):
        answer = _done(_merge(vault, address, memory_refs.memory_ref(KEPT_ID), new=ARCHIVED))
        assert "already one page, \u201cBryony Vale\u201d" in json.dumps(answer, ensure_ascii=False), answer
    refused = _undo(vault, memory_refs.memory_ref(MERGED_ID))
    assert way_back in refused["message"], refused

    assert _files(vault) == before


def _fact(vault: Path, unit_ref: str, path: str) -> tuple[str, str, str | None]:
    """What a read of one fact answers: its status, the page, and the fact's text."""
    answer = _done(_call(vault, None, "read_memory", path=path, unit_ref=unit_ref))
    return answer["status"], answer["parent"]["path"], answer.get("unit", {}).get("content")


def test_a_reference_to_a_fact_opens_that_fact_or_says_that_it_stayed_behind(tmp_path: Path, vault_backend: str) -> None:  # noqa: F811
    """A reference that opens another fact, because both pages used one name for two."""
    links = "![[Bryony#^clocks]]\n\n![[Bryony#^voice]]\n\n![[Bryony#^job]]"
    vault = _vault(tmp_path, {
        MERGED: _person("Bryony", "- [fact] She mends clocks. ^clocks\n- [fact] She sings. ^voice\n- [fact] She sails. ^job", MERGED_ID),
        KEPT: _person("Bryony Vale", "- [fact] She mends clocks. ^clocks\n- [fact] She sings. ^alto\n- [fact] She paints. ^job", KEPT_ID),
        LINKER: _page("Clock repairs", links, type="insight"),
    })
    stood = {"clocks": "She mends clocks.", "voice": "She sings.", "job": "She sails."}

    def opened() -> dict[str, tuple[str, str, str | None]]:
        return {name: _fact(vault, f"{memory_refs.memory_ref(MERGED_ID)}#{name}", MERGED) for name in stood}

    def linked() -> list[str | None]:
        """The facts that a page shows where it links them, and that the graph holds."""
        if vault_backend == "file":
            return []  # A page shows the facts that it embeds only in a store.
        shown = _done(_call(vault, None, "read_memory", path=LINKER, expand_embeds=True))["embeds"]
        assert shown["state"] == "ready", shown
        return [item.get("markdown") for item in shown["items"]]

    before = opened()
    assert before == {name: ("found", MERGED, text) for name, text in stood.items()}
    first = linked()

    _done(_merge(vault))

    assert opened() == {
        "clocks": ("found", KEPT, "She mends clocks."), "voice": ("found", KEPT, "She sings."), "job": ("missing", KEPT, None),
    }
    assert _fact(vault, f"{memory_refs.memory_ref(KEPT_ID)}#job", KEPT) == ("found", KEPT, "She paints.")
    # The last link stays as it is written: by the kept page's title it would name that page's own fact.
    with library_scope():
        resolver = find_module.shared_resolver(vault)
        by_title = vault_module.render_title_links(links, vault, resolver=resolver).text
    assert by_title == links.replace("Bryony#^clocks", "Bryony Vale#^clocks")
    assert [text and text.partition("^")[0] for text in linked()] == (
        [] if vault_backend == "file" else ["- [fact] She mends clocks. ", "- [fact] She sings. ", None]
    )

    _done(_undo(vault))
    assert opened() == before and linked() == first


# ---- Classes and readers -------------------------------------------------------------------------------------


def _classes(vault: Path, rel: str) -> Any:
    return vault_module.parse_frontmatter(_files(vault)[rel])[0].get("sensitivity")


def test_both_pages_get_the_classes_of_both_and_an_undo_takes_none_away(tmp_path: Path) -> None:
    """A page that loses its protection through an undo, also one that got a class after the merge."""
    vault = _vault(tmp_path, {MERGED: _person("Bryony", "Sees a doctor in May.", MERGED_ID, sensitivity=["health"])})

    answer = _done(_merge(vault))

    assert (_classes(vault, KEPT), _classes(vault, ARCHIVED)) == (["health"], ["health"])
    assert "\u201cBryony Vale\u201d now has the sensitivity class \u201chealth\u201d too" in answer["user_summary"]
    assert [(item["page"], item["class"]) for item in answer["classes_added"]] == [("Bryony Vale", "health")]

    _save(vault, KEPT, _files(vault)[KEPT].replace("sensitivity: [health]", "sensitivity: [health, financial]"))
    assert _classes(vault, KEPT) == ["health", "financial"]
    answer = _done(_undo(vault))

    assert (_classes(vault, KEPT), _classes(vault, MERGED)) == (["health", "financial"], ["health", "financial"])
    assert {(item["page"], item["class"]) for item in answer["classes_added"]} == {
        ("Bryony Vale", "health"), ("Bryony", "financial"),
    }
    assert f"path='{KEPT}'" in answer["classes_added"][-1]["remove_with"]


@pytest.mark.parametrize("vault_backend", ["store"], indirect=True)  # Files alone cannot prove the classes of a page.
@pytest.mark.parametrize("merged_is_private", [True, False])
def test_a_caller_without_a_class_reads_neither_page_and_finds_no_name_of_either(
    tmp_path: Path, merged_is_private: bool,
) -> None:
    """A caller who learns the private name, or gets a page back, because the other of the two pages was open."""
    pages = {
        KEPT: _person("Bryony Vale", "She repairs clocks.", KEPT_ID),
        MERGED: _person("Bryony", "Met at the harbour fair.", MERGED_ID, aliases=["Bry"]),
    }
    private, opened = (MERGED, KEPT) if merged_is_private else (KEPT, MERGED)
    pages[private] = pages[private].replace("type: entity\n", "type: entity\nsensitivity: [health]\n", 1)
    vault = _vault(tmp_path, pages, selector='sensitivity: ["health"]')
    caller = _principal(PRINCIPAL_AUDIENCE)
    names = ("Bryony", "Bryony Vale", "Bry", KEPT, MERGED, *(form(item) for item in (KEPT_ID, MERGED_ID) for form in FORMS.values()))

    def reads() -> dict[str, str | None]:
        return {name: _opened(vault, name, caller) for name in names}

    assert set(reads().values()) == {None, opened}
    _done(_merge(vault))
    _settle(vault)
    assert set(reads().values()) == {None}
    said = json.dumps([_call(vault, caller, "read_memory", path=name) for name in ("Bry", "clocks", "harbour")])
    assert "Vale" not in said and "Bryony" not in said
    _done(_undo(vault))
    _settle(vault)
    assert set(reads().values()) == {None}


@pytest.mark.usefixtures("granted_writer")
def test_a_page_that_the_caller_may_not_see_answers_as_one_that_does_not_exist(tmp_path: Path) -> None:
    """A merge or an undo that tells a caller that a private page exists, how it is called, or what it became."""
    folder = f"{PEOPLE}/Private"
    private, second = f"{folder}/Cedra.md", f"{folder}/Cedra Holt.md"
    vault = _vault(tmp_path, {
        private: _person("Cedra", "Lives in the mill.", "22222222-2222-4333-8444-555555555555", aliases=["Ced"]),
        second: _person("Cedra Holt", "Lives in the mill.", "33333333-2222-4333-8444-555555555555"),
    }, scope="Entities/People/Private/**")
    writer = _writer(PRINCIPAL_AUDIENCE)

    def told(name: str, identity: str) -> str:
        page, archived = f"{folder}/{name}.md", f"{folder}/_archive/{name}.md"
        answers = [
            _merge(vault, page, KEPT, principal=writer), _merge(vault, MERGED, page, principal=writer),
            _undo(vault, archived, page, principal=writer),
            _undo(vault, memory_refs.memory_ref(identity), page, principal=writer),
            *(_call(vault, writer, "read_memory", path=address) for address in (name, page, archived, identity)),
        ]
        assert all("__error__" in answer for answer in answers), answers
        return json.dumps(answers).replace(name, "<name>").replace(identity, "<id>").replace(quote(name), "<name>")

    absent = told("Nobody", "44444444-2222-4333-8444-555555555555")
    before = _files(vault)
    assert told("Cedra", "22222222-2222-4333-8444-555555555555") == absent
    assert _files(vault) == before

    _done(_merge(vault, private, second))

    after = _files(vault)
    assert told("Cedra", "22222222-2222-4333-8444-555555555555") == absent
    assert "Cedra" not in json.dumps(_call(vault, writer, "read_memory", path="Ced"))
    assert _files(vault) == after
    _done(_merge(vault, principal=writer))  # The caller may merge; the answers above are not about that right.


# ---- What is refused, and what a failure leaves ---------------------------------------------------------------


def test_a_refused_merge_says_what_to_change_and_writes_nothing(tmp_path: Path) -> None:
    """A merge of two things that no undo and no reader could tell apart again."""
    place, note = f"{KB}/Entities/Places/Hull.md", f"{NOTES}/Tide tables.md"
    source, evidence = f"{KB}/Sources/Articles/Fair.md", f"{KB}/Evidence/Fair programme.md"
    profile, private = f"{PEOPLE}/Owner.md", f"{PEOPLE}/Private/Bryony.md"
    vault = _vault(tmp_path, {
        place: _person("Hull", "A port.", OTHER_ID).replace("entity_type: person", "entity_type: place"),
        note: _page("Tide tables", "High water at noon.", type="insight", title="Tide tables"),
        source: _page("Fair", "The harbour fair.", type="source", title="Fair"),
        evidence: _page("Fair programme", "The programme.", type="evidence", title="Fair programme"),
        profile: _page("Owner", "Repairs clocks.", type="profile", title="Owner"),
        private: _person("Bryony", "Her address.", "22222222-2222-4333-8444-555555555555"),
    }, scope="Entities/People/Private/**")
    before = _files(vault)
    cases = {
        "one page": (MERGED, MERGED, {}, "already one page"),
        "another entity type": (MERGED, place, {}, "correct the type of one page first"),
        "another note type": (note, KEPT, {}, "correct the type of one page first"),
        "a source": (source, KEPT, {}, "keeps what was captured as it was"),
        "evidence": (evidence, KEPT, {}, "keeps what was captured as it was"),
        "a profile page": (profile, KEPT, {}, "change the profile itself"),
        "other readers": (private, KEPT, {}, "give both the same access first"),
        "other readers, the other way": (KEPT, private, {}, "give both the same access first"),
        "not the archive": (MERGED, KEPT, {"new": f"{PEOPLE}/Bryony old.md"}, f"pass `new_path` as {ARCHIVED}"),
        "no such page": (f"{PEOPLE}/Nobody.md", KEPT, {}, "NOT_FOUND"),
    }

    for name, (old, into, more, reason) in cases.items():
        for only_checked in (True, False):
            answer = _merge(vault, old, into, validate_only=only_checked, **more)
            said = json.dumps(answer, ensure_ascii=False)
            assert reason in said and (name == "one page" or "__error__" in answer), (name, only_checked, answer)
            assert name == "no such page" or "__error__" not in answer or "FOUND" not in said, (name, answer)
    assert "preview" in _merge(vault, preview_digest="0" * 64)["message"]

    assert _files(vault) == before


def _fail(*_args: Any, **_kwargs: Any) -> None:
    raise OSError("the disk is full")


@pytest.mark.parametrize("stage", ["first page", "second page"])
def test_a_failure_while_a_merge_or_its_undo_is_written_leaves_both_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, vault_backend: str,  # noqa: F811
) -> None:
    """One page that is archived while the other knows nothing of it, so that its name and its text lead nowhere."""
    vault = _vault(tmp_path)
    broken = {
        ("file", "first page"): (move_file, "_held_rename"),
        ("file", "second page"): (move_file, "batch_atomic_write"),
        ("store", "first page"): (write, "_move_page"),
        ("store", "second page"): (write, "_put_page"),
    }[vault_backend, stage]

    def refuses(call: Any) -> None:
        before = _files(vault)
        with monkeypatch.context() as patch:
            patch.setattr(*broken, _fail)
            assert "__error__" in call(vault)
        assert _files(vault) == before
        assert {address: _opened(vault, address) for address in (MERGED, KEPT)} == opened

    opened = {MERGED: MERGED, KEPT: KEPT}
    refuses(_merge)
    _done(_merge(vault))
    opened = {MERGED: KEPT, KEPT: KEPT}
    refuses(_undo)
    _done(_undo(vault))

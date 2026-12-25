"""The two texts that a merge writes, and the exact way back.

OpenSpec merge-two-pages-in-one-call, tasks A.9 and A.10. These tests need no vault: what a merge changes on each
page, what its entry records, and that the undo gives the first bytes back for every way a field can be written.
"""

from __future__ import annotations

import pytest

from evermatter import memory_refs, page_lineage, page_merge, semantic_units, vault

PEOPLE = "Knowledge Base/Entities/People"
KEPT, MERGED, THIRD = (f"{PEOPLE}/{name}.md" for name in ("Bryony Vale", "Bryony", "B. Vale"))
KEPT_ID, MERGED_ID, THIRD_ID = (f"00000000-0000-4000-8000-0000000000{number}" for number in ("a1", "a2", "a3"))


def page(rel: str, *fields: str, body: str = "She repairs clocks.\n", identity: str | None = None) -> page_merge.Page:
    title = rel.rpartition("/")[2].removesuffix(".md")
    lines = ["type: entity", f"title: {title}", *([f"exomem_id: {identity}"] if identity else []), *fields]
    return page_merge.Page(rel, "---\n" + "\n".join(lines) + f"\n---\n\n# {title}\n\n{body}")


def facts(item: page_merge.Page, identity: str) -> tuple[semantic_units.SemanticUnit, ...]:
    return semantic_units.parse_semantic_units(item.text, path=item.rel, parent_ref=memory_refs.memory_ref(identity)).units


def join(
    kept: page_merge.Page, merged: page_merge.Page, *, classes: tuple[str, ...] = (), operation: str = "merge-1",
    kept_id: str = KEPT_ID, merged_id: str = MERGED_ID,
) -> page_merge.Texts:
    entry = page_lineage.MergedPage(
        merged_id, merged.title, merged.rel, operation=operation, by=page_merge.BY_MOVE, at="2026-12-25T10:00:00Z",
        anchors=page_merge.fact_map(facts(merged, merged_id), facts(kept, kept_id)),
    )
    archived = f"{PEOPLE}/_archive/{merged.rel.rpartition('/')[2]}"
    return page_merge.merge_texts(kept, merged, archived=archived, classes=classes, entry=entry, kept_id=kept_id)


def test_the_merge_names_the_kept_page_and_records_the_merged_one():
    kept = page(KEPT, "aliases:", "- B. Vale", identity=KEPT_ID)
    merged = page(MERGED, "status: active", "aliases: [Bry, b. vale]", identity=MERGED_ID)

    done = join(kept, merged)

    front, body, _block = vault.parse_frontmatter(done.merged)
    assert body.startswith(
        "> This page is now part of [[Knowledge Base/Entities/People/Bryony Vale|Bryony Vale]]. "
        "Nothing here was deleted.\n\n"
    )
    assert body.endswith("# Bryony\n\nShe repairs clocks.\n")
    assert (front["status"], front["superseded_by"]) == ("archived", [f"[[{PEOPLE}/Bryony Vale]]"])
    after = page_merge.Page(KEPT, done.kept)
    # "b. vale" is a name that the kept page has already.
    assert after.front["aliases"] == ["B. Vale", "Bryony", "Bry"]
    (entry,) = page_lineage.merged_pages(after.front)
    assert (entry.id, entry.title, entry.path) == (MERGED_ID, "Bryony", MERGED)
    assert (entry.archived, entry.by, entry.operation) == (f"{PEOPLE}/_archive/Bryony.md", "files.move", "merge-1")
    assert (entry.prior, entry.added) == ({"status": "active"}, {"aliases": ["Bryony", "Bry"]})
    assert entry.hash == vault.content_hash(done.merged)
    assert done.kept.startswith(kept.text[: kept.text.index("- B. Vale")]), "no earlier byte of the kept page moves"


ODD_FIELDS = {
    "no field": ((), ()),
    "quoted status": ((), ('status: "active"  # since spring',)),
    "a link and a list": (("aliases: [B. Vale]",), ('superseded_by: "[[Old Bryony]]"', "status: active")),
    "one alias as text": (("aliases: B. Vale",), ("status: 'draft'",)),
    "an empty list": (("aliases: []",), ("superseded_by:", "- '[[Old Bryony]]'", "status: active")),
    "an empty value": (("aliases:",), ("superseded_by:", "status: active")),
    "a commented list": (("aliases:", "  - B. Vale  # her signature", "  # more to come", "updated: 2026-01-02"), ()),
    "a list in quotes": (("aliases: ['B. Vale', \"Vale, B.\"]",), ()),
}


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("name", ODD_FIELDS)
def test_the_way_back_gives_the_first_bytes(name, newline):
    ends = [
        page_merge.Page(item.rel, item.text.replace("\n", newline))
        for item in (page(KEPT, *ODD_FIELDS[name][0], identity=KEPT_ID), page(MERGED, *ODD_FIELDS[name][1], identity=MERGED_ID))
    ]

    done = join(*ends)
    back = page_merge.split_texts(done.kept, done.merged, page_lineage.merged_pages(page_merge.Page(KEPT, done.kept).front)[-1], ())

    assert (back.kept, back.merged) == (ends[0].text, ends[1].text)


@pytest.mark.parametrize("ending", ["---", "---\n", "---\n\n", "---\nOne line"])
def test_a_page_without_text_below_its_fields_comes_back_too(ending):
    kept = page(KEPT, identity=KEPT_ID)
    merged = page_merge.Page(MERGED, f"---\ntype: entity\ntitle: Bryony\nexomem_id: {MERGED_ID}\n{ending}")

    done = join(kept, merged)

    assert "> This page is now part of" in done.merged
    assert page_merge.split_texts(done.kept, done.merged, done.entry, ()).merged == merged.text


def test_an_undo_leaves_the_ids_and_the_classes_that_the_merge_gave():
    kept, merged = page(KEPT, "sensitivity: [money]"), page(MERGED, "sensitivity: [health]")

    done = join(kept, merged, classes=("health", "money"))
    back = page_merge.split_texts(done.kept, done.merged, done.entry, ("health", "money"))

    ends = [page_merge.Page(KEPT, back.kept), page_merge.Page(MERGED, back.merged)]
    assert [(end.id, end.front["sensitivity"]) for end in ends] == [
        (KEPT_ID, ["money", "health"]), (MERGED_ID, ["health", "money"]),
    ]
    assert all("merged_from" not in end.front and "aliases" not in end.front for end in ends)


def test_later_text_stays_on_both_pages():
    kept, merged = page(KEPT, "aliases: [B. Vale]", identity=KEPT_ID), page(MERGED, "status: active", identity=MERGED_ID)
    done = join(kept, merged)
    kept_now = done.kept.replace("[B. Vale, Bryony]", "[B. Vale, Bryony, Bee]") + "She moved in June.\n"
    merged_now = done.merged.replace("# Bryony\n", "A line above.\n\n# Bryony\n") + "She sings.\n"
    assert "Bee" in kept_now

    back = page_merge.split_texts(kept_now, merged_now, done.entry, ())

    assert page_merge.Page(KEPT, back.kept).front["aliases"] == ["B. Vale", "Bee"]
    assert back.kept.endswith("She repairs clocks.\nShe moved in June.\n")
    assert back.merged == merged.text.replace("# Bryony\n", "A line above.\n\n# Bryony\n") + "She sings.\n"


def test_a_page_that_goes_on_takes_the_earlier_merge_with_it_and_gives_it_back():
    first = join(
        page(KEPT, identity=KEPT_ID, body="- [fact] Repairs clocks. ^work\n"),
        page(MERGED, identity=MERGED_ID, body="- [fact] Repairs clocks. ^job\n- [fact] Sings on Sundays. ^sings\n"),
    )
    middle = page_merge.Page(KEPT, first.kept)
    third = page(THIRD, identity=THIRD_ID, body="- [fact] Repairs clocks. ^trade\n")

    second = join(third, middle, operation="merge-2", kept_id=THIRD_ID, merged_id=KEPT_ID)

    held = page_lineage.merged_pages(page_merge.Page(THIRD, second.kept).front)
    assert [(entry.id, entry.anchors) for entry in held] == [
        # "job" is "work" on the middle page and "trade" here; the fact that was left behind still opens no other.
        (MERGED_ID, {"job": "trade", "sings": None, "work": "trade"}), (KEPT_ID, {"work": "trade"}),
    ]
    back = page_merge.split_texts(second.kept, second.merged, second.entry, ())
    assert (back.kept, back.merged) == (third.text, middle.text)


def test_each_fact_reference_that_differs_has_a_row():
    kept = page(KEPT, body="- [fact] Likes tea. ^tea\n- [fact] Works in York. ^work\n- [fact] Paid in cash. ^job\n- [fact] Sings.\n")
    merged = page(
        MERGED,
        body="- [fact] Likes tea. ^tea\n- [fact] Works in York. ^city\n- [fact] Drives a van. ^job\n"
             "- [fact] Sings. ^voice\n- [fact] Paid in cash.\n- [fact] Reads at night.\n",
    )
    theirs, ours = facts(merged, MERGED_ID), facts(kept, KEPT_ID)
    cash = theirs[4]

    rows = page_merge.fact_map(theirs, ours)

    assert rows == {
        "city": "work",
        # The kept page's own "job" is another fact.
        "job": None,
        "voice": f"unit-{ours[3].fingerprint}",
        f"unit-{cash.fingerprint}": "job",
    }


def test_a_title_with_a_bracket_cannot_end_the_link_of_the_notice():
    kept = page_merge.Page(KEPT, f'---\ntype: entity\ntitle: "Vale | [Bryony]]"\nexomem_id: {KEPT_ID}\n---\nText\n')

    done = join(kept, page(MERGED, identity=MERGED_ID))

    assert "[[Knowledge Base/Entities/People/Bryony Vale|Vale Bryony]]. Nothing" in done.merged
    assert page_merge.split_texts(done.kept, done.merged, done.entry, ()).kept == kept.text

"""How a removal compares words, cuts one text and repairs its links; and the scanner of these suites."""

from __future__ import annotations

import base64
import json
import unicodedata

import pytest
from statement_removal_memory import SENTENCE, WORDS
from statement_scan import holds

from evermatter.statement_removal import lineage, links, text_cut
from evermatter.statement_removal.marks import Cut, Named, RemovalRefused, Whole, by_page
from evermatter.statement_removal.wordings import Wordings


@pytest.mark.parametrize("form", [
    WORDS.upper(), f"x{WORDS}y", json.dumps({"why": json.dumps(SENTENCE)}), "2026-07-14-mira-swims-daily.md",
    base64.b64encode(SENTENCE.encode()).decode(), base64.b64encode(b"a" + SENTENCE.encode()).decode(),
    base64.urlsafe_b64encode(b"ab" + SENTENCE.encode()).decode(),
])
def test_the_scanner_finds_the_words_in_each_form(form):
    assert holds(form.encode(), (WORDS,))
    assert not holds(form.encode(), ("John Smith",))


@pytest.mark.parametrize(("wording", "text", "held"), [
    ("John Smith", "john  \n SMITH left.", True),
    ("John Smith", "John Smithson left.", True),
    ("John Smith", "John S. Smith left.", False),
    ("John Smith", "Notes/john-smith.md", True),
    ("Zoë", unicodedata.normalize("NFD", "Zoë"), True),
    ("Zoë", "Zoe", False),
    ("Zoë", "Notes/zoe.md", True),
    ("Straße 9", "STRASSE 9", True),
    ("9 St. Mary's Quay", "Notes/9-st-mary-s-quay.md", True),
])
def test_words_are_compared_without_case_also_inside_a_longer_one(wording, text, held):
    assert Wordings([wording]).holds(text) is held


def test_words_are_replaced_where_folding_makes_the_text_longer():
    assert Wordings(["Straße 9"]).replaced("Große STRASSE 9, dann Straße 90.") == (
        "Große removed on request, dann Straße 90."
    )


@pytest.mark.parametrize(("name", "left"), [
    ("Mira swims daily plan", "plan"),
    ("Plan - Mira swims daily", "Plan"),
    ("2026-07-14-mira-swims-daily", "2026-07-14-removed-on-request"),
    ("Mira swims daily", "removed on request"),
    ("Tide", "Tide"),
])
def test_a_name_keeps_what_is_not_the_words(name, left):
    assert text_cut.name_without(name, Wordings([WORDS])) == left


def _cut(text: str, stretch: str = SENTENCE, before: str = "", after: str = "") -> str:
    return text_cut.cut(text, [Cut("page", stretch, before, after)])


@pytest.mark.parametrize(("text", "left"), [
    (f"Calm. {SENTENCE} Tide.\n", "Calm. Tide.\n"),
    (f"{SENTENCE} Tide.\n", "Tide.\n"),
    (f"Calm. {SENTENCE}\n", "Calm.\n"),
    (f"Calm.\r\n{SENTENCE} Tide.\r\n", "Calm.\r\nTide.\r\n"),
    (f"- a\r\n- {SENTENCE}\r\n- b\r\n", "- a\r\n- b\r\n"),
    (f"1. a\n2. {SENTENCE} ^mira\n3. b\n", "1. a\n3. b\n"),
    (f"- a\n- [ ] {SENTENCE}\n", "- a\n"),
    (f"- {SENTENCE}\n  - b\n", "-\n  - b\n"),
    (f"# Tide\n\n{SENTENCE}\n\nCalm.\n", "# Tide\n\nCalm.\n"),
    (f"# Tide\n\n### {SENTENCE}\n\nCalm.\n", "# Tide\n\nCalm.\n"),
    (f"    code  {SENTENCE}  end\n", "    code   end\n"),
    (f"Calm. {SENTENCE}", "Calm."),
])
def test_only_the_stretch_goes_with_what_it_leaves_empty(text, left):
    assert _cut(text) == left


def test_the_text_around_a_mark_tells_two_places_apart():
    text = f"Tide. {SENTENCE} Calm. {SENTENCE} Moon."
    assert _cut(text, before="Calm. ", after=" Moon") == f"Tide. {SENTENCE} Calm. Moon."
    with pytest.raises(RemovalRefused) as refused:
        _cut(text)
    assert refused.value.code == "REMOVAL_MARK_AMBIGUOUS" and WORDS not in str(refused.value)


def test_a_mark_whose_surroundings_changed_is_refused():
    with pytest.raises(RemovalRefused) as refused:
        _cut(f"Tide. {SENTENCE} Calm.", before="Moon. ")
    assert refused.value.code == "REMOVAL_PAGE_CHANGED"
    assert WORDS not in str(refused.value) and "Moon" not in str(refused.value)


def test_a_mark_that_would_break_the_front_matter_is_refused():
    page = f'---\ntype: note\nsummary: "{SENTENCE}"\n---\n# Tide\n'
    with pytest.raises(RemovalRefused) as refused:
        _cut(page, f'{SENTENCE}"')
    assert refused.value.code == "REMOVAL_FRONTMATTER"
    assert _cut(page) == '---\ntype: note\nsummary: ""\n---\n# Tide\n'


def test_a_page_is_cut_or_goes_whole_and_never_both():
    with pytest.raises(RemovalRefused) as refused:
        by_page([Cut("page", SENTENCE), Whole("page", "0" * 64, shown=True)])
    assert refused.value.code == "REMOVAL_MARK_CONFLICT"
    assert [marked.page for marked in by_page([Named("b"), Cut("a", SENTENCE), Named("a")])] == ["b", "a"]


def test_nothing_goes_whole_that_was_not_shown_whole():
    with pytest.raises(RemovalRefused) as refused:
        by_page([Cut("other", SENTENCE), Whole("page", "0" * 64, shown=False)])
    assert refused.value.code == "REMOVAL_NOT_SHOWN" and "Fetch the whole text first" in refused.value.remediation


LINKED = "[[Notes/Mira swims daily]], [[mira swims daily#^one|she]], ![[Mira swims daily]] and [[Tide]]"
KNOWN = links.Names(
    frozenset({"knowledge base/notes/mira swims daily", "notes/mira swims daily"}), frozenset({"mira swims daily"}),
)


def test_links_follow_a_renamed_page_in_the_form_that_they_had():
    assert links.repointed(LINKED, KNOWN, "Knowledge Base/Notes/plan.md", Wordings([WORDS]))[0] == (
        "[[Notes/plan]], [[plan#^one|she]], ![[plan]] and [[Tide]]"
    )


def test_links_to_a_page_that_is_gone_become_words():
    assert links.unlinked(LINKED, KNOWN, Wordings([WORDS]))[0] == (
        "removed on request, removed on request, removed on request and [[Tide]]"
    )
    assert links.unlinked(LINKED, KNOWN, Wordings(["John Smith"]))[0] == (
        "Mira swims daily, she, Mira swims daily and [[Tide]]"
    )


def test_a_link_in_a_code_block_is_text():
    text = f"```\n{LINKED}\n```\n"
    assert links.unlinked(text, KNOWN, Wordings([WORDS]))[0] == text


def test_only_the_older_paths_that_hold_the_words_leave_a_page():
    text = "---\ntype: note\nmoved_from:\n  - Notes/Mira swims daily.md\n  - Notes/Tide.md\n---\n# Moon\n"
    assert lineage.without_wordings(text, Wordings([WORDS])) == (
        "---\ntype: note\nmoved_from: [Notes/Tide.md]\n---\n# Moon\n"
    )
    assert lineage.without_wordings(text, Wordings(["John Smith"])) == text

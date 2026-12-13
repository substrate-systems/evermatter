"""Exact name mentions in page prose. Fixtures are invented."""

from __future__ import annotations

import unicodedata

from evermatter import entity_recurrence, name_mentions


def _entry(path: str, title: str, *aliases: str) -> entity_recurrence.RegistryEntry:
    names = (title, *aliases)
    return entity_recurrence.RegistryEntry(
        path=path, title=title, names=names,
        identities=frozenset(entity_recurrence.identity_key(name) for name in names),
        tokens=frozenset(), entity_type="concept", entity_family="concept",
    )


INDEX = name_mentions.build_index([
    _entry("E/Marin Holt.md", "Marin Holt", "Marin"),
    _entry("E/Marin Holt Partners.md", "Marin Holt Partners"),
    _entry("E/Harbour Supply Co.md", "Harbour Supply Co"),
    _entry("E/Kestrel.md", "Kestrel (sailing boat)", "the Kestrel"),
    _entry("E/Dana Reyes.md", "Dana Reyes", "Dana"),
    _entry("E/Dana Freight.md", "Dana Freight", "Dana"),
    _entry("E/Zoë Åberg.md", "Zoë Åberg"),
    _entry("E/Signal.md", "Signal"),
])


def _found(text: str, index: name_mentions.NameIndex = INDEX) -> list[tuple[str, str]]:
    return [(m.path.removeprefix("E/").removesuffix(".md"), m.written) for m in
            name_mentions.find_mentions(text, index, name_mentions.prose_mask(text))]


def test_a_title_and_an_alias_match_whatever_their_case_and_punctuation() -> None:
    assert _found("MARIN HOLT, the kestrel and (Harbour Supply Co).") == [
        ("Marin Holt", "MARIN HOLT"), ("Kestrel", "the kestrel"), ("Harbour Supply Co", "Harbour Supply Co"),
    ]


def test_the_longest_name_wins_over_a_shorter_name_inside_it() -> None:
    assert _found("Marin Holt Partners arrived, and Marin Holt Senior did not.") == [
        ("Marin Holt Partners", "Marin Holt Partners"), ("Marin Holt", "Marin Holt"),
    ]


def test_a_name_that_two_entities_answer_to_is_never_offered_and_takes_no_shorter_match() -> None:
    assert _found("Dana signed. Dana Reyes witnessed.") == [("Dana Reyes", "Dana Reyes")]


def test_a_name_is_matched_on_word_boundaries_and_unicode() -> None:
    assert _found("Marinas and Marinade, but Zoë Åberg came.") == [("Zoë Åberg", "Zoë Åberg")]


def test_a_one_word_name_matches_only_in_its_written_form() -> None:
    assert _found("The signal was weak, SIGNAL too, but Signal held.") == [("Signal", "Signal")]


def test_name_changes_distinguish_spelling_and_ownership() -> None:
    before = name_mentions.build_index([_entry("E/Reed.md", "Amber Tannery", "Reed", "Willow")])
    after = name_mentions.build_index([
        _entry("E/Reed.md", "AMBER TANNERY", "REED"),
        _entry("E/Willow.md", "Willow"),
    ])
    assert name_mentions.changed_spellings(before.names_by_path, after.names_by_path) == {
        "E/Reed.md": {"reed": {"Reed", "REED"}, "willow": {"Willow"}},
        "E/Willow.md": {"willow": {"Willow"}},
    }


def test_candidate_terms_cover_the_exact_matchers_normalisation() -> None:
    index = name_mentions.build_index([
        _entry("E/TM.md", "TM Services"),
        _entry("E/Crème.md", "Crème"),
        _entry("E/C++.md", "C++"),
    ])
    body = "(™\u00a0Services) sent **Cre\u0300me**, and C++ arrived."
    matches = name_mentions.find_mentions(body, index, name_mentions.prose_mask(body))
    assert [mention.written for mention in matches] == ["™\u00a0Services", "Cre\u0300me", "C++"]
    terms = set(name_mentions.candidate_terms(body).split())
    for mention in matches:
        query = name_mentions.candidate_query(entity_recurrence.identity_key(mention.written))
        assert set(query.split()) <= terms


def test_a_combining_mark_belongs_to_its_letter_and_is_never_trimmed_off() -> None:
    plain = name_mentions.build_index([_entry("E/Quirene.md", "Quirene")])
    accented = name_mentions.build_index([_entry("E/Quirené.md", "Quirené")])
    decomposed = f"{unicodedata.normalize('NFD', 'Quirené')} arrived."
    assert _found(decomposed, plain) == [], "the accent is not punctuation to cut"
    assert _found(decomposed, accented) == [("Quirené", decomposed.removesuffix(" arrived."))]


def test_a_long_registered_name_keeps_its_exact_spelling() -> None:
    title = "C" + "edar" * 40
    index = name_mentions.build_index([_entry("E/Long.md", title)])
    body = f"{title} replied."
    assert _found(body, index) == [("Long", title)]
    query = name_mentions.candidate_query(entity_recurrence.identity_key(title))
    assert query in name_mentions.candidate_terms(body).split()


def test_deep_markup_does_not_hide_a_literal_name() -> None:
    index = name_mentions.build_index([_entry("E/Signal.md", "Signal"), _entry("E/Language.md", "C++")])
    body = '**"((Signal))"** and ((**"C++"**)).'
    assert _found(body, index) == [("Signal", "Signal"), ("Language", "C++")]
    terms = name_mentions.candidate_terms(body).split()
    assert name_mentions.candidate_query("signal") in terms
    assert name_mentions.candidate_query("c++") in terms


def test_a_name_never_spans_a_line_break() -> None:
    assert _found("Harbour Supply\nCo opened.") == []
    assert _found("Harbour Supply\rCo opened.") == []


def test_a_name_is_visible_next_to_markup_or_a_typographic_dash() -> None:
    body = "Signal—then [read more](notes.md),Signal returned."
    assert _found(body) == [("Signal", "Signal"), ("Signal", "Signal")]
    assert name_mentions.candidate_query("signal") in name_mentions.candidate_terms(body).split()
    literal = name_mentions.build_index([
        _entry("E/Signal.md", "Signal"), _entry("E/Whole.md", "Signal—then"),
    ])
    assert _found("Signal—then arrived.", literal) == [("Whole", "Signal—then")]


def test_a_block_id_is_never_offered_as_prose() -> None:
    assert _found("The launch is tomorrow. ^Signal\n\nSignal arrived.") == [("Signal", "Signal")]


def test_text_that_is_not_prose_is_never_read() -> None:
    text = "\n".join([
        "---", "note: Marin Holt", "---", "# Marin Holt", "",
        "- `Marin Holt` in code, [Marin Holt](a.md), ![Marin Holt](b.png), <b>Marin Holt</b>,",
        "- Keep <span> Marin Holt </span> out of the note text search.",
        "- [[Marin Holt]] and [[Marin Holt|Marin]] and https://example.org/Marin_Holt and https://Marin.example/x",
        "", '[reference]: details.md "Marin Holt"', '[reference]: duplicate.md "Marin Holt"',
        "", "```", "Marin Holt", "```", "", "<!-- Marin Holt -->", "", "Plain Marin Holt.",
    ])
    assert _found(text) == [("Marin Holt", "Marin Holt")]
    assert name_mentions.find_mentions(text, INDEX, name_mentions.prose_mask(text))[0].start == text.rindex("Marin Holt")


def test_bare_web_addresses_are_inert_even_when_an_entity_has_the_name() -> None:
    index = name_mentions.build_index([
        _entry("E/Site.md", "Site", "www.example.org"),
        _entry("E/Other site.md", "Other site", "example.net"),
    ])
    assert _found("See www.example.org, then example.net.", index) == []


def test_an_obsidian_comment_is_never_read_and_an_unclosed_one_hides_the_rest() -> None:
    text = "Marin Holt %%Kestrel (sailing boat) in a hidden comment%% and `%%` then Signal %%Dana Reyes"
    assert _found(text) == [("Marin Holt", "Marin Holt"), ("Signal", "Signal")]


def test_a_table_header_a_fence_inline_code_and_a_block_id_each_stay_out_of_prose() -> None:
    text = "\n".join([
        "| Signal | Marin Holt |", "| --- | --- |", "| Dana Reyes | cell |", "",
        "```", "^Signal Kestrel (sailing boat)", "```", "",
        "Harbour Supply Co met `a ^Signal` today. ^Signal", "",
        "Zoë Åberg left. ^Marin",
    ])
    assert _found(text) == [
        ("Dana Reyes", "Dana Reyes"), ("Harbour Supply Co", "Harbour Supply Co"), ("Zoë Åberg", "Zoë Åberg"),
    ]

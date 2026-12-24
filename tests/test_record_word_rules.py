"""The matching rules of `record_words`, on the shared cases and on generated rows. No store, no index."""

from __future__ import annotations

import random

from test_record_words import CASES, COLLECTIONS, DATA, WEAK, rows_of

from evermatter import record_words as rules
from evermatter import working_set_index

STOPWORDS = working_set_index.STOPWORDS


def world() -> tuple[list[rules.Row], dict[tuple[str, int], str]]:
    """The cases' collections as rows, and the key that a reply shows for each row."""
    rows, keys = [], {}
    for name, spec in COLLECTIONS.items():
        for number, item in enumerate(rows_of(spec)):
            values = [rules.value_of(text, names_row=field in spec["key"]) for field, text in item.items()
                      if spec["fields"][field] == "string"]
            rows.append(rules.Row(name, number, 1, tuple(value for value in values if value)))
            keys[name, number] = " · ".join(str(item[field]) for field in spec["key"] if field in item)
    return rows, keys


ROWS, KEYS = world()


def uncommon(case: dict, words):
    """The stems that the case's page counts leave uncommon; None when it says that they cannot be read."""
    pages = case.get("pages", {"total": 1000, "words": {}})
    if pages is None:
        return None
    return {stem for word in words for stem in word.stems if pages["words"].get(stem, 0) <= rules.page_cap(pages["total"])}


def found(turn: str, rows=ROWS, named=(), case=None) -> dict[str, list[str]]:
    words = rules.words_of([turn], STOPWORDS).words
    chosen = rules.select(words, rows, uncommon=uncommon(case or {}, words), named=named)
    return {name: [KEYS[match.row.collection, match.row.row_id] for match in matches]
            for name, matches in chosen.matches.items()}


def test_the_rules_give_the_rows_of_every_case():
    faults = {}
    for case in CASES:
        named = [name for name, route in case.get("reached", {}).items() if route not in WEAK]
        got = found(case["turn"], named=named, case=case)
        # A reply shows at most five rows, and a `first` case goes on with rows that the rules do not choose.
        shown = {name: rows[:5] if "rows" in case["expect"].get(name, {}) else rows[:len(case["expect"].get(name, {}).get("first", rows))]
                 for name, rows in got.items()}
        want = {name: entry.get("rows") or entry["first"] for name, entry in case["expect"].items()}
        if list(shown.items()) != list(want.items()):
            faults[case["id"]] = (shown, want)
    assert not faults


def test_an_ordinary_message_brings_no_records():
    """In a vault with few pages no word is common yet, so there the case names what still comes: the known cost."""
    ordinary, faults = DATA["ordinary"], {}
    many = {"pages": {"total": 500, "words": {stem: 21 for word in rules.words_of(ordinary["common"], STOPWORDS).words
                                              for stem in word.stems}}}
    for case in ordinary["turns"]:
        got = list(found(case["turn"], case=many)), list(found(case["turn"]))
        if got != ([], case.get("few_pages", [])):
            faults[case["turn"]] = got
    assert not faults


def test_the_rules_alone():
    faults = {}
    for case in DATA["rule_cases"]:
        rows = [rules.Row(row["in"], row["id"] + more, row.get("changed", 1), tuple(value for value in (
                    rules.value_of(row.get("name", ""), names_row=True),
                    *(rules.value_of(text, names_row=False) for text in row.get("other", ()))) if value))
                for row in case["rows"] for more in range(row.get("times", 1))]
        words, cut = rules.words_of([case.get("focus", ""), case["turn"]], STOPWORDS)
        got = rules.select(words, rows, uncommon=uncommon(case, words), named=case.get("named", ()))
        shown = {name: [match.row.row_id for match in matches] for name, matches in got.matches.items()}
        said = {name: {str(match.row.row_id): list(match.words) for match in matches} for name, matches in got.matches.items()}
        want = list(case["expect"].items()), case.get("omitted", 0), case.get("cut", False), case.get("left_out", [])
        # Each word that is left out names the lists that hold it, those with the most rows first.
        left_in = [(word, list(lists.items())) for word, lists in got.left_in.items()]
        lists_ok = [*got.left_in] == [*got.left_out] and all(got.left_in.values()) and (
            "left_in" not in case or left_in == [(word, list(lists.items())) for word, lists in case["left_in"].items()])
        if (list(shown.items()), got.omitted, cut, list(got.left_out)) != want or said != case.get("words", said) or not lists_ok:
            faults[case["id"]] = (shown, got.omitted, cut, got.left_out, said if "words" in case else None)
    assert not faults


def test_which_words_of_a_turn_count():
    # A third entry adds the vault's own stop words, which are left out by their surface form.
    got = [[turn, [word.text for word in rules.words_of([turn], STOPWORDS.union(*more)).words], *more]
           for turn, _words, *more in DATA["turns"]]
    assert got == DATA["turns"]


def test_a_value_is_classed_by_its_length_and_whether_it_names_the_row():
    values = [(text, names_row, rules.value_of(text, names_row=names_row)) for text, names_row, _kind in DATA["values"]]
    assert [[text, names_row, value.kind if value else None] for text, names_row, value in values] == DATA["values"]


def test_the_page_bound_is_one_in_a_hundred_with_a_floor():
    assert [[pages, rules.page_cap(pages)] for pages, _cap in DATA["page_caps"]] == DATA["page_caps"]


def generated(seed: int, most: int = 120):
    """A small random vault over a small alphabet of invented words, and a turn made of the same words."""
    pick = random.Random(seed)
    names = [f"{start}{end}" for start in ("kel", "zor", "hal", "mir") for end in ("vo", "dan", "tesk")]
    rows = []
    for number in range(pick.randint(1, most)):
        texts = [(" ".join(pick.choices(names, k=pick.choice((1, 2, 3, 6)))), at == 0) for at in range(pick.randint(1, 3))]
        rows.append(rules.Row(pick.choice("abcd"), number, pick.randint(1, 5),
                              tuple(rules.value_of(text, names_row=first) for text, first in texts)))
    words = rules.words_of([" ".join(pick.sample(names, pick.randint(1, 4)))], STOPWORDS).words
    return pick, rows, words, {stem for word in words for stem in word.stems if pick.random() < 0.8}


def test_naming_a_collection_never_loses_a_row_and_the_order_given_never_matters():
    served = 0
    for seed in range(300):
        served += check_generated(*generated(seed))
    # Most worlds must serve something, or the properties hold over nothing.
    assert served > 150


def check_generated(pick, rows, words, rare) -> bool:
    plain = rules.select(words, rows, uncommon=rare)
    shuffled = rows[:]
    pick.shuffle(shuffled)
    assert rules.select(words, shuffled, uncommon=rare) == plain
    for name, matches in plain.matches.items():
        named = rules.select(words, rows, uncommon=rare, named=[name])
        # The same rows in the same order come first, so the few rows that a reply shows are the same too.
        assert named.matches[name][:len(matches)] == matches
    assert len(plain.matches) <= rules.REACHED_BY_WORDS
    # Every row that is served holds a word of the turn, and says which.
    assert all(match.words for matches in plain.matches.values() for match in matches)
    return bool(plain.matches)


def narrowed(rows, words, named):
    """What an index offers: whole rows, one more than the bound for each stem, pair of stems, and stem in a named list."""
    stems = [stem for word in words for stem in word.stems]

    def first(test):
        return [row for row in rows if any(test(row, value.stems.union(*value.runs)) for value in row.values)][:rules.WORD_ROWS + 1]

    offered = [first(lambda _row, held, stem=stem: stem in held) for stem in stems]
    offered += [first(lambda _row, held, one=one, two=two: one in held and two in held) for one in stems for two in stems]
    offered += [first(lambda row, held, stem=stem, name=name: row.collection == name and stem in held)
                for stem in stems for name in named]
    return list({row: None for some in offered for row in some})


def test_an_index_that_reads_one_row_past_each_bound_gives_the_same_result():
    cut = 0
    for seed in range(300):
        pick, rows, words, rare = generated(seed, most=400)
        named = pick.sample("abcd", pick.randint(0, 2))
        offered = narrowed(rows, words, named)
        cut += sum(any(stem in value.stems for value in row.values for word in words for stem in word.stems) for row in rows) > len(offered)
        some, whole = (rules.select(words, given, uncommon=rare, named=named) for given in (offered, rows))
        assert some._replace(left_in={}) == whole._replace(left_in={})
        for word, lists in some.left_in.items():
            # Of a word past the bound only some rows are read, so only some of its lists are known, and it says so.
            assert lists == whole.left_in[word] or word in some.open_ended and lists.keys() <= whole.left_in[word].keys()
    # Many worlds must hold rows that the index leaves out, or the property holds over nothing.
    assert cut > 100


def test_unreadable_page_counts_leave_only_the_collections_that_the_turn_names():
    words = rules.words_of(["zorblex cable"], STOPWORDS).words
    assert rules.select(words, ROWS, uncommon=None).matches == {}
    assert list(rules.select(words, ROWS, uncommon=None, named=["gear"]).matches) == ["gear"]

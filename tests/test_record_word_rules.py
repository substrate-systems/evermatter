"""The matching rules of `record_words`, on the shared cases and on generated rows. No store, no index."""

from __future__ import annotations

import random

from test_record_words import CASES, COLLECTIONS, WEAK, rows_of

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
            keys[name, number] = " · ".join(str(item[field]) for field in spec["key"])
    return rows, keys


ROWS, KEYS = world()


def uncommon(case: dict, words):
    """The words that the case's page counts leave uncommon; None when it says that they cannot be read."""
    pages = case.get("pages", {"total": 1000, "words": {}})
    if pages is None:
        return None
    return [word for word in words if pages["words"].get(word.text, 0) <= rules.page_cap(pages["total"])]


def found(turn: str, rows=ROWS, named=(), case=None) -> dict[str, list[str]]:
    words = rules.words_of([turn], STOPWORDS)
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


TURNS = (
    ("I haven't, didn't, wouldn't, can't and don't", []),
    ("I haven’t seen it", ["seen"]),
    ("Zorblex's cable", ["zorblex", "cable"]),
    ("l'imprimante de l'aspirateur-balai", ["imprimante", "aspirateur", "balai"]),
    ("Zorblex'in Halvard'i", ["zorblex", "halvard"]),
    ("O'Brien", ["brien"]),
    ("two tests, another test", ["two", "tests", "another"]),
    ("the 26800 and the", []),
    ("내 우산", ["우산"]),
    ("LG TV", []),
)


def test_which_words_of_a_turn_count():
    got = [(turn, [word.text for word in rules.words_of([turn], STOPWORDS)]) for turn, _words in TURNS]
    assert got == list(TURNS)


def test_the_vaults_own_stop_words_are_left_out_by_their_surface_form():
    assert [word.text for word in rules.words_of(["la casa de Maria"], STOPWORDS | {"la", "casa"})] == ["maria"]


VALUES = (
    ("one two three four", False, rules.LABEL),
    ("one two three four five", False, rules.PHRASE),
    ("one two three four five six seven eight nine", False, None),
    ("one two three four five six seven eight nine", True, rules.NAME),
    (" ".join(["word"] * 41), True, None),
    ("空調機", False, rules.LABEL),
    ("空調機は去年の夏に買ったが保証書がまだ見つからないので店に電話する", False, None),
    ("", True, None),
)


def test_a_value_is_classed_by_its_length_and_whether_it_names_the_row():
    values = [(text, names_row, rules.value_of(text, names_row=names_row)) for text, names_row, _kind in VALUES]
    assert [(text, names_row, value.kind if value else None) for text, names_row, value in values] == list(VALUES)


def test_the_page_bound_is_one_in_a_hundred_with_a_floor():
    assert [rules.page_cap(pages) for pages in (0, 500, 2000, 2001, 5000)] == [20, 20, 20, 21, 50]


def generated(seed: int):
    """A small random vault over a small alphabet of invented words, and a turn made of the same words."""
    pick = random.Random(seed)
    names = [f"{start}{end}" for start in ("kel", "zor", "hal", "mir") for end in ("vo", "dan", "tesk")]
    rows = []
    for number in range(pick.randint(1, 120)):
        texts = [(" ".join(pick.choices(names, k=pick.choice((1, 2, 3, 6)))), at == 0) for at in range(pick.randint(1, 3))]
        rows.append(rules.Row(pick.choice("abcd"), number, pick.randint(1, 5),
                              tuple(rules.value_of(text, names_row=first) for text, first in texts)))
    words = rules.words_of([" ".join(pick.sample(names, pick.randint(1, 4)))], STOPWORDS)
    return pick, rows, words, [word for word in words if pick.random() < 0.8]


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
        assert {match.row for match in matches} <= {match.row for match in named.matches[name]}
    assert len(plain.matches) <= rules.REACHED_BY_WORDS
    # Every row that is served holds a word of the turn, and says which.
    assert all(match.words for matches in plain.matches.values() for match in matches)
    return bool(plain.matches)


def test_unreadable_page_counts_leave_only_the_collections_that_the_turn_names():
    words = rules.words_of(["zorblex cable"], STOPWORDS)
    assert rules.select(words, ROWS, uncommon=None).matches == {}
    assert list(rules.select(words, ROWS, uncommon=None, named=["gear"]).matches) == ["gear"]

"""The searched phrases of a removal (OpenSpec remove-item-from-cloud-cell, "A searched phrase")."""

from __future__ import annotations

import pytest

from evermatter import unicode_forms
from evermatter.cell_remove_phrases import Phrases, holds_words, readings, shown, words

TEXT = "Nine grey boats lay in the harbour before the evening tide turned to the north."
#: Twelve and twenty-four characters of a script that writes no spaces between words.
TWELVE = "海辺の灯台守は船を数えた。"
LONG = "海辺の灯台守は夕方の潮が北へ変わる前に港の船を数えた。"


def holds(item: str, place: str) -> bool:
    return Phrases([item]).find(place) is not None


@pytest.mark.parametrize("quote", [
    "nine grey boats lay in the harbour before",
    "He wrote: “NINE grey boats, lay in\n> the harbour -- before” and left.",
    "Nine\u00a0grey boats lay in the har\u00adbour before",
    "harbour before the evening tide turned to the",
], ids=["lower case", "punctuation, a quote mark and a new line", "a hard space and a soft hyphen", "from the middle"])
def test_a_run_of_eight_words_is_found_however_it_is_written(quote):
    """Defect: a quote with another case, line break or mark passes for the writer's own words."""
    assert holds(TEXT, quote)


def test_seven_words_and_a_part_of_a_word_are_no_phrase():
    """Defect: a search that matches less than the design says floods the owner with lines."""
    assert not holds(TEXT, "nine grey boats lay in the harbour")
    assert not holds(TEXT, "nine grey boats lay in the harbour beforehand")
    assert not holds(TEXT, "grey nine boats lay in the harbour before the day")


def test_a_short_text_is_one_phrase_and_a_shorter_one_is_named():
    """Defect: a text of a few words is not searched, and nobody is told."""
    phrases = Phrases(["Count the grey boats", "Two words", TWELVE])
    assert len(phrases) == 2 and phrases.unsearched == (1,)
    assert phrases.find("Please count the grey boats today") and phrases.find(f"ある人が「{TWELVE}」と書いた")
    assert phrases.find("count the boats") is None and phrases.find("two words") is None


def test_a_script_without_spaces_is_searched_by_its_characters():
    """Defect: a whole sentence counts as one word, so no quote of it is ever found."""
    assert holds(LONG, LONG[:24]) and holds(LONG, LONG[2:26])
    assert not holds(LONG, LONG[:20])
    # A word counts three and such a character one, so four words and twelve characters make a phrase.
    mixed = "the grey boats of 海辺の灯台守は夕方の潮が北へ変わる"
    assert holds(mixed, "the grey boats of 海辺の灯台守は夕方の潮が")
    assert not holds(mixed, "the grey boats of 海辺の灯台守は夕方")


def test_each_text_counts_for_itself():
    """Defect: two texts are joined, so words that never stood together count as a phrase."""
    first, second = TEXT.split(" before ")
    joined = "lay in the harbour the evening tide turned"
    assert Phrases([first, second]).find(joined) is None
    assert Phrases([f"{first} {second}"]).find(joined) is not None


def test_what_is_found_says_which_words_match_and_how_much_else_there_is():
    """Defect: the owner cannot see whether a place holds one sentence or the whole text."""
    found = Phrases([TEXT]).find(f"Before it. {TEXT} After it, {TEXT}")
    assert found is not None
    assert found.passages == ("nine grey boats lay in the harbour before the evening tide turned to the north",)
    assert found.other_words == 4 and len(found.phrases) == 8
    quote = Phrases([TEXT]).find("the harbour before the evening tide turned to")
    assert quote is not None and quote.phrases < found.phrases


def test_a_decomposed_text_reads_the_same():
    """Defect: a page from a system that writes accents apart holds a copy that nobody finds."""
    text = "Le gardien é très âgé, il a compté neuf bateaux gris"
    assert words(unicode_forms.normalize("NFD", text)) == words(text)
    assert shown(words("Le Gardien, très âgé")) == "le gardien très âgé"


def test_a_title_is_found_as_whole_words():
    """Defect: a title such as "Tide" names every page that holds the word "tidewater"."""
    assert holds_words("About the Tide Plan of May", words("Tide Plan"))
    assert not holds_words("About the tide planner", words("Tide Plan"))
    assert not holds_words("anything", [])


@pytest.mark.parametrize("hidden", [
    'x{"a": "one\\ntwo"}', "one%20two", "one+two%21", "one&nbsp;two", '"{\\"a\\": \\"one\\\\ntwo\\"}"', "one\\x20two",
], ids=["a cut out piece of json", "an address", "a form", "html", "json in json", "yaml"])
def test_every_way_to_write_a_text_gives_its_words(hidden):
    """Defect: a program's escapes glue two words together, and a copied passage is not found."""
    assert any(holds_words(text, ["one", "two"]) for text in readings(hidden))


def test_a_text_without_escapes_has_one_reading():
    """Defect: a plain text is read many times, so a search takes a multiple of its time."""
    assert list(readings("The bill was high, 20% more & rising.")) == ["The bill was high, 20% more & rising."]

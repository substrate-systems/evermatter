"""Which entry of a word list a caller means, one rule for every field that takes a word.

A save is never refused for how its caller spells a known word, and no word is taken for another one in silence.

- `same_spelling` reads only case and the kind of separator as one word. It serves a person's own lists, such as
  projects and the options of a record field, where `Ms` and `M` or `<10` and `>10` are two entries.
- `same_word` also reads a joined spelling and a regular plural as one word. It serves the fixed words of a call and
  the shipped words of a vocabulary, and its answer needs no remark.
- `meant_word` reads the plural or the joined form of a word that a person added, or a slip of the keyboard
  (`typed_slip`), which is only read as an entry that Evermatter ships. Its caller says so in the reply (`note`).
- `near_words` only finds the entries to name.

None guesses a meaning: two entries that fit equally well give None, a slip never changes a word's first letter
(`confirmed` and `unconfirmed` say opposite things), and a sign or a digit is never dropped or changed.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import re
from collections.abc import Container, Iterable, Iterator, Mapping

from . import unicode_forms

_APART = re.compile(r"[\W_]+")
_DIGITS = re.compile(r"\d+")
#: What stands between two parts of a word. Before the first part, after the last one, or after a space and before a
#: digit it is a sign: `-5`, `B-` and `level -1`.
_BETWEEN = re.compile(r"(?<=[^\W_])(?![\s_]+-+\d)[\s_-]+(?=[^\W_])")
_JOINED = re.compile(r"(?<=[^\W\d])-(?=\w)|(?<=\d)-(?=[^\W\d])")
#: A plural is read as its singular from this many letters of the singular on, so `as` and `a` stay two words.
STEM_CHARS = 3
#: A shorter part with two letters swapped or one doubled is often another word, such as `form` and `from`.
SLIP_CHARS = 6
#: Up to this length, two words that both have a capital letter are one only when they agree in case.
CASE_CHARS = 3
#: A part this long rarely becomes another word by one letter more or less, as `contacts` becomes `contracts`.
LETTER_CHARS = 9

_NOTES: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("word_match_notes", default=None)


@functools.lru_cache(maxsize=4096)
def _parts(word: str) -> tuple[str, ...]:
    return tuple(part for part in _APART.split(unicode_forms.normalize("NFKC", word).casefold()) if part)


@functools.lru_cache(maxsize=4096)
def _spelled(word: str) -> str:
    """`word` with one case and one kind of separator, and every sign and digit in its place."""
    return _BETWEEN.sub("-", unicode_forms.normalize("NFC", word).casefold().strip())  # NFKC reads `10²` as `102`


def _two_capitals(word: str, spelling: str) -> bool:
    """Whether the case of two short words tells them apart, as it does for the units `mW` and `MW`."""
    return len(word) <= CASE_CHARS and word != spelling and word != word.lower() and spelling != spelling.lower()


@functools.lru_cache(maxsize=4096)
def _forms(word: str) -> frozenset[str]:
    """The spellings under which `word` is compared: its parts joined, each part and the whole in the singular."""
    from .working_set_index import fold_plural

    # A separator between two digits stays: `1-12` and `11-2` are two entries.
    parts = _JOINED.split(_spelled(word))
    joined = "".join(parts)
    singular = {fold_plural(joined), "".join(fold_plural(part) for part in parts)}
    if joined.endswith("s") and not joined.endswith("ss"):  # `cases`, which `fold_plural` leaves alone
        singular.add(joined[:-1])
    if joined.endswith("sis"):  # `analysis` and `analyses`
        singular.add(fold_plural(f"{joined[:-3]}ses"))
    return frozenset({joined, *(form for form in singular if len(form) >= STEM_CHARS)} - {""})


def known(keys: Iterable[str], aliases: Mapping[str, str] | None = None) -> dict[str, str]:
    """Each spelling of a list, mapped to the entry that it names."""
    return {**{key: key for key in keys}, **(aliases or {})}


def same_spelling(word: object, spellings: Mapping[str, str]) -> str | None:
    """The one entry that `word` names when only its case or its kind of separator differ, else None."""
    if not isinstance(word, str):
        return None
    if word in spellings:
        return spellings[word]
    found = {entry for spelling, entry in spellings.items() if _spelled(word) == _spelled(spelling)
             and not _two_capitals(word.strip(), spelling)}
    return found.pop() if len(found) == 1 else None


def same_word(word: object, spellings: Mapping[str, str], shipped: Container[str] | None = None) -> str | None:
    """The one entry that `word` names when only its case, separators or a regular plural differ, else None.

    Its answer is not told to anyone, so give the `shipped` spellings wherever a person can add entries: the plural or
    the joined form of a word that a person added can be another word, such as `custom` and `customs` (`meant_word`).
    """
    if not isinstance(word, str):
        return None
    if (same := same_spelling(word, spellings)) is not None:
        return same
    found = _in_another_form(word, spellings)
    entry = next(iter(found)) if len(found) == 1 else None
    return entry if entry is not None and (shipped is None or any(form in shipped for form in found[entry])) else None


def meant_word(word: object, spellings: Mapping[str, str], shipped: Container[str]) -> str | None:
    """The one entry that `word` most likely means, for a caller who says so in the reply, else None.

    It is the plural or the joined form of any entry (`other_form`), or a slip of a `shipped` one.
    """
    return other_form(word, spellings) or typed_slip(word, spellings, shipped)


def other_form(word: object, spellings: Mapping[str, str]) -> str | None:
    """The one entry that `word` is the plural, the singular or the joined form of, else None."""
    found = _in_another_form(word, spellings) if isinstance(word, str) else {}
    return next(iter(found)) if len(found) == 1 else None


def _in_another_form(word: str, spellings: Mapping[str, str]) -> dict[str, list[str]]:
    """Each entry with the spellings of it that are `word` in the plural, the singular or joined."""
    forms = _forms(word)
    found: dict[str, list[str]] = {}
    for spelling, entry in spellings.items():
        if forms & _forms(spelling):
            found.setdefault(entry, []).append(spelling)
    return found


def near_words(word: object, spellings: Mapping[str, str], *, widely: bool = False) -> tuple[str, ...]:
    """Each entry that `word` is close to or a plural of, the closest first, also where the first letter differs.

    `report` is as close to `record` as a slip is, so a caller names the entry and does not take it.

    With `widely` each word takes two edits, and a digit counts as a letter does: `therapy-2027` is near `therapy-2026`.
    It serves a caller that must miss none, because it keeps a privacy label.
    """
    from .category_counts import allowed_edits
    from .project_keys import _levenshtein, _neighbours_swapped

    if not isinstance(word, str) or not (sent := "".join(_parts(word))):
        return ()
    found: dict[str, int] = {entry: 0 for entry in _in_another_form(word, spellings)}
    for spelling, entry in spellings.items():
        held = "".join(_parts(spelling))
        if not held:
            continue
        if not widely and _DIGITS.findall(held) != _DIGITS.findall(sent):
            continue
        allowed = 2 if widely else allowed_edits(sent, held)
        edits = 1 if _neighbours_swapped(sent, held) else _levenshtein(sent, held, max_dist=allowed)
        if edits <= allowed:
            found[entry] = min(edits, found.get(entry, edits))
    return tuple(sorted(found, key=lambda entry: (found[entry], entry)))


def typed_slip(word: object, spellings: Mapping[str, str], shipped: Container[str]) -> str | None:
    """The one `shipped` entry that `word` can only be a slip of, else None.

    One part of the word has two neighbours swapped, a letter doubled, or one letter too few or many, and every other
    part is the same. Each part is measured alone, so a neighbour never makes a short word long enough to be read:
    `contact-list` and `contract-list` stay two words. A changed letter is no slip: `report` and `record`.

    Only entries of `shipped` are read, because an entry that a person added can be one letter from any other word.
    """
    if not isinstance(word, str):
        return None
    sent = _parts(word)
    found = {entry for spelling, entry in spellings.items() if _slipped(sent, _parts(spelling))}
    entry = found.pop() if len(found) == 1 else None
    return entry if entry is not None and entry in shipped else None


def _slipped(sent: tuple[str, ...], held: tuple[str, ...]) -> bool:
    from .project_keys import _neighbours_swapped

    differing = [pair for pair in zip(sent, held, strict=False) if pair[0] != pair[1]]
    if len(sent) != len(held) or len(differing) != 1:
        return False
    ((left, right),) = differing
    if left[0] != right[0] or _DIGITS.findall(left) != _DIGITS.findall(right):
        return False
    longer, shorter = (left, right) if len(left) > len(right) else (right, left)
    if len(shorter) >= SLIP_CHARS and (_neighbours_swapped(left, right) or _doubled(longer, shorter)):
        return True
    return len(shorter) >= LETTER_CHARS and len(longer) == len(shorter) + 1 and any(
        longer[:at] + longer[at + 1:] == shorter for at in range(len(longer)))


def _doubled(longer: str, shorter: str) -> bool:
    """Whether `longer` is `shorter` with one of its letters typed twice."""
    return len(longer) == len(shorter) + 1 and any(
        longer[at] == longer[at + 1] and longer[:at] + longer[at + 1:] == shorter for at in range(len(shorter)))


@contextlib.contextmanager
def notes() -> Iterator[list[str]]:
    """Collect what the matches in this block have to say to the caller, each once and in order."""
    said: list[str] = []
    token = _NOTES.set(said)
    try:
        yield said
    finally:
        _NOTES.reset(token)


def note(text: str) -> None:
    """Say `text` in the reply of the save that runs now. Outside one it goes nowhere."""
    said = _NOTES.get()
    if said is not None and text not in said:
        said.append(text)

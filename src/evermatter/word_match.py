"""Which entry of a word list a caller means, one rule for every field that takes a word.

A save is never refused for how its caller spells a known word. `same_word` reads case, spaces, hyphens,
underscores and a regular plural as one word, so its answer needs no remark. `typed_slip` reads a slip of the
keyboard, and a caller that acts on it says so in the reply (`note`). `near_word` only finds the entry to name.

Neither guesses a meaning: two entries that fit equally well give None, a slip never changes a word's first
letter (`confirmed` and `unconfirmed` say opposite things) and never a digit (`atlas-1` and `atlas-2` are two
projects).
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import re
from collections.abc import Iterable, Iterator, Mapping

from . import unicode_forms

_APART = re.compile(r"[\W_]+")
_DIGITS = re.compile(r"\d+")
#: A shorter word with two letters swapped or one doubled is often another word, such as `form` and `from`.
SLIP_CHARS = 6
#: A word this long rarely becomes another word by one letter more or less, as `contacts` becomes `contracts`.
LETTER_CHARS = 9
#: The same for a list that takes no new word, where `plain` and `cause` would still be read as `plan` and `case`.
CLOSED_CHARS = 5

_NOTES: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar("word_match_notes", default=None)


@functools.lru_cache(maxsize=4096)
def _parts(word: str) -> tuple[str, ...]:
    return tuple(part for part in _APART.split(unicode_forms.normalize("NFKC", word).casefold()) if part)


@functools.lru_cache(maxsize=4096)
def _forms(word: str) -> frozenset[str]:
    """The spellings under which `word` is compared: its parts joined, each part and the whole in the singular."""
    from .working_set_index import fold_plural

    parts = _parts(word)
    joined = "".join(parts)
    forms = {joined, fold_plural(joined), "".join(fold_plural(part) for part in parts)}
    if joined.endswith("s") and not joined.endswith("ss"):  # `cases`, which `fold_plural` leaves alone
        forms.add(joined[:-1])
    if joined.endswith("sis"):  # `analysis` and `analyses`
        forms.add(fold_plural(f"{joined[:-3]}ses"))
    return frozenset(forms - {""})


def known(keys: Iterable[str], aliases: Mapping[str, str] | None = None) -> dict[str, str]:
    """Each spelling of a list, mapped to the entry that it names."""
    return {**{key: key for key in keys}, **(aliases or {})}


def same_word(word: object, spellings: Mapping[str, str]) -> str | None:
    """The one entry that `word` names when only its case, separators or a regular plural differ, else None."""
    if not isinstance(word, str):
        return None
    if word in spellings:
        return spellings[word]
    forms = _forms(word)
    found = {entry for spelling, entry in spellings.items() if forms & _forms(spelling)}
    return found.pop() if len(found) == 1 else None


def near_word(word: object, spellings: Mapping[str, str], *, any_start: bool = False) -> str | None:
    """The one entry that `word` is close to, else None. Two entries within reach are no answer.

    `report` is as close to `record` as a slip is, so a caller names the entry and does not take it.

    With `any_start` the first letter may differ too, for a caller that only names the entry and never takes it.
    """
    from .category_counts import allowed_edits
    from .project_keys import _levenshtein, _neighbours_swapped

    if not isinstance(word, str) or not (sent := "".join(_parts(word))):
        return None
    found = set()
    for spelling, entry in spellings.items():
        held = "".join(_parts(spelling))
        if not held or (held[0] != sent[0] and not any_start) or _DIGITS.findall(held) != _DIGITS.findall(sent):
            continue
        allowed = allowed_edits(sent, held)
        if _neighbours_swapped(sent, held) or _levenshtein(sent, held, max_dist=allowed) <= allowed:
            found.add(entry)
    return found.pop() if len(found) == 1 else None


def typed_slip(word: object, spellings: Mapping[str, str], *, closed: bool = False) -> str | None:
    """The one entry that `word` can only be a slip of: two neighbours swapped, a letter doubled, or one too few or many.

    A changed letter is no slip, because it makes another word: `report` and `record`, `funding` and `finding`. In a
    list that takes new words a missing letter does so too, `contacts` and `contracts`, so there the word must be long.
    A `closed` list takes no other word, so a shorter one is enough.
    """
    if not isinstance(word, str) or len(sent := "".join(_parts(word))) < (CLOSED_CHARS if closed else SLIP_CHARS):
        return None
    from .project_keys import _neighbours_swapped

    found = set()
    for spelling, entry in spellings.items():
        held = "".join(_parts(spelling))
        if not held or held[0] != sent[0] or _DIGITS.findall(held) != _DIGITS.findall(sent):
            continue
        if (_neighbours_swapped(sent, held) or _doubled(sent, held) or _doubled(held, sent)
                or _letter_more(_parts(word), _parts(spelling), closed) or _letter_more(_parts(spelling), _parts(word), closed)):
            found.add(entry)
    return found.pop() if len(found) == 1 else None


def _letter_more(longer: tuple[str, ...], shorter: tuple[str, ...], closed: bool) -> bool:
    """Whether one part of `longer` has one letter more than its counterpart and every other part is the same."""
    if len(longer) != len(shorter) or sum(map(len, shorter)) < (CLOSED_CHARS if closed else LETTER_CHARS):
        return False
    differing = [(left, right) for left, right in zip(longer, shorter, strict=True) if left != right]
    if len(differing) != 1:
        return False
    ((left, right),) = differing
    return len(right) >= CLOSED_CHARS and any(left[:at] + left[at + 1:] == right for at in range(len(left)))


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

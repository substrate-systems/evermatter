"""When a stored text holds a wording: one comparison for text, links, file names and logged paths."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass

#: A wording with at most this many letters stands inside many other words.
SHORT = 3
_ROUNDS = 1024


def fold(text: str) -> str:
    """The form in which texts are compared: composed accents, no case. Line breaks stay where they are."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


@dataclass(frozen=True, slots=True)
class _Form:
    pattern: re.Pattern[str]
    #: The longest word of the form. A text without it cannot match, and a plain search is the cheaper test.
    probe: str
    letters: int
    #: A one-word file-name form that lost an accent or a sign is another word in running text.
    names_only: bool = False


def _form(text: str, *, names_only: bool = False) -> _Form:
    words = text.split()
    return _Form(
        re.compile(r"\s++".join(map(re.escape, words))), max(words, key=len), len("".join(words)), names_only,
    )


class Wordings:
    """The wordings of one search, each in its written form and in the forms a file name gives it."""

    def __init__(self, wordings: Sequence[str], look: Callable[[], object] = bool) -> None:
        self._look = look
        self.short = [
            number for number, wording in enumerate(wordings, 1)
            if sum(character.isalnum() for character in wording) <= SHORT
        ]
        forms: dict[str, bool] = {}
        for wording in wordings:
            for text, names_only in _spellings(wording):
                forms[text] = forms.get(text, True) and names_only
        self._forms = [_form(text, names_only=names_only) for text, names_only in forms.items()]
        #: Whether some form counts only where a file is named, so that links must be looked at on their own.
        self.differ_in_names = any(form.names_only for form in self._forms)
        self.longest = max(map(len, forms))

    def lines(self, text: str, *, first: int = 1, names: bool = False, least_letters: int = 0) -> list[int]:
        """The lines of `text` on which a wording starts, counted from `first`."""
        return sorted({line for line, _last in self.spans(text, first=first, names=names, least_letters=least_letters)})

    def spans(
        self, text: str, *, first: int = 1, names: bool = False, least_letters: int = 0,
    ) -> set[tuple[int, int]]:
        """The first and last line of every place where a wording stands in `text`."""
        folded = fold(text)
        found: set[tuple[int, int]] = set()
        for form in self._forms:
            if (form.names_only and not names) or form.letters < least_letters or form.probe not in folded:
                continue
            line, position = first, 0
            for number, match in enumerate(form.pattern.finditer(folded)):
                if not number % _ROUNDS:
                    self._look()
                line += folded.count("\n", position, match.start())
                position = match.start()
                found.add((line, line + folded.count("\n", match.start(), match.end())))
        return found

    def in_name(self, name: str) -> bool:
        return bool(self.lines(name, names=True))

    def in_names(self, names: Iterable[str]) -> bool:
        return self.differ_in_names and any(map(self.in_name, names))


def _spellings(wording: str) -> Iterator[tuple[str, bool]]:
    from ..vault import sanitize_title_filename, slugify_title

    written = fold(" ".join(wording.split()))
    yield written, False
    if (title := fold(sanitize_title_filename(wording))):
        yield title, False
    if any(character.isalnum() for character in wording):
        # The whole slug, and the slug at the length that a file name is cut to.
        for slug in {fold(slugify_title(wording, max_length=len(wording) * 4)), fold(slugify_title(wording))}:
            yield slug, "-" not in slug and slug != written

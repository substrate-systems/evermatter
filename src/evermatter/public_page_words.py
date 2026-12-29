"""Which passages of one reply of a public page hold the words that an agent looks for.

How two forms of a word match and how a long passage is cut is shared with `video_research`. Its ranking is not: it
compares several videos and shows few passages of each. Here case and the accents of Latin letters do not count.
The text is a stranger's: every step grows with its length and no faster.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from . import bm25, video_research

#: The longest text and the most words that one call may look for.
MOST_CHARS, MOST_WORDS = 300, 40
#: A longer text is split into words in steps, because some of them take longer than the text grows. The steps
#: overlap, so that a word at the end of one is whole in the next.
_STEP, _OVERLAP = 10_000, 100


class Words:
    """The words to look for, each as it was written and in the form that is compared."""

    def __init__(self, given: str) -> None:
        self._written = {} if len(given) > MOST_CHARS else {
            word.forms[-1]: word.forms[0] for word in bm25.written_words(given)}
        self.asked = video_research.asked_words(self._written)
        if not 0 < len(self.asked) <= MOST_WORDS:
            raise ValueError(f"`words` takes 1 to {MOST_WORDS} words, in {MOST_CHARS} characters at most")
        self._asked = video_research.Asked(self.asked)

    def named(self, words: Iterable[str] | None = None) -> str:
        return ", ".join(f'"{self._written[word]}"' for word in (self.asked if words is None else words))

    def held(self, text: str) -> frozenset[str]:
        said = {word for at in range(0, len(text), _STEP) for word in _split(text[at:at + _STEP + _OVERLAP])}
        return frozenset(self._asked.held(dict.fromkeys(said, 1)))

    def excerpt(self, text: str, held: Iterable[str]) -> str:
        """The text, or the stretches of a long one that show each of the words."""
        shown = ""
        for word in sorted(held, key=self.asked.index):
            if not shown or word not in self.held(shown):
                shown += ("\n" if shown else "") + video_research.excerpt(text, [word], _split)
        return shown

    def best(self, held: Sequence[frozenset[str]], *, further: bool) -> tuple[list[int], str]:
        """Of the passages, by the words that each holds, those to show in their order, and what a person is told.

        `further` says whether the site has a further page.
        """
        holding = Counter(word for one in held for word in one)
        there = [word for word in self.asked if holding[word]]
        # A word in most of the passages says little about any of them, unless there is no other word.
        rarer = [word for word in there if holding[word] <= len(held) / 2]
        counting = frozenset(rarer or there)
        # Two passages are compared by the rarest word that each holds, then by the next. A sum of weights would let many
        # common words of a question outdo its one rare word. The last number puts the one with more words first.
        chosen = sorted((at for at, one in enumerate(held) if one & counting),
                        key=lambda at: [*sorted(holding[word] for word in held[at]), len(held) + 1])
        missing = [word for word in self.asked if word not in there]
        spelling = "Field names and yes or no values are not searched. Captions spell names in their own way, so try another spelling."
        page = " Only this page of the site was searched, and it has a further one." if further else ""
        if not chosen:
            return [], (f"{self.named()}: not in this reply as written, in none of its {_passages(len(held))}. {spelling}"
                        f"{page or ' The site named no further page.'}")
        whole = sum(len(one) == len(self.asked) for one in held)
        told = f"{whole or 'None'} of {_passages(len(held))} of this reply {'holds' if whole == 1 else 'hold'} "
        told += f"all of the words {self.named()}" if len(self.asked) > 1 else self.named()
        if some := len(chosen) - whole:
            told += f". {some}{' other' if whole else ''} {'holds' if some == 1 else 'hold'} some of them and {'is' if some == 1 else 'are'} shown"
        told += ". The rest is not shown." if len(chosen) < len(held) else "."
        if missing:
            told += f" Not there as written: {self.named(missing)}. {spelling}"
        if common := [word for word in there if word not in counting]:
            told += f" In most passages, so not counted: {self.named(common)}."
        return chosen, told + page


def _passages(count: int) -> str:
    return "1 passage" if count == 1 else f"{count} passages"


def _split(text: str) -> list[str]:
    return [word.forms[-1] for word in bm25.written_words(text)]

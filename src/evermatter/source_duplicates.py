"""One play that two submission paths reported, matched one to one (OpenSpec `connected-sources`, design D6).

A player can scrobble to a provider directly while the provider also imports the same play from another service, so
one play arrives twice, seconds apart, from two clients. This module only matches stored rows; `source_refresh` reads
the rows of a time range and writes each mark through an ordinary keyed update. Which fields it reads is pack data
(`connected_sources.Duplicates`). No row is ever removed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from . import unicode_forms
from .connected_sources import Duplicates


def _folded(value: Any) -> str | None:
    """Text compared case-blind after NFKC, so two clients' spellings of one title meet; None for no text."""
    return unicode_forms.normalize("NFKC", value).casefold() if isinstance(value, str) and value.strip() else None


def _client(spec: Duplicates, row: Mapping[str, Any]) -> str | None:
    value = row.get(spec.client)
    return value if isinstance(value, str) and value else None


def same_recording(spec: Duplicates, first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """Whether both rows name one recording: by its identifier when both carry one, else by every text field."""
    ours, theirs = first.get(spec.recording), second.get(spec.recording)
    if isinstance(ours, str) and ours and isinstance(theirs, str) and theirs:
        return ours == theirs
    return all((text := _folded(first.get(name))) is not None and text == _folded(second.get(name))
               for name in spec.text)


def taken(spec: Duplicates, rows: Iterable[Mapping[str, Any]], key: str) -> set[str]:
    """The item keys already out of matching: marked rows, rows a person set uncounted, and each marked row's partner.

    An existing pair is kept, so a report that arrives later pairs only with a row left unpaired, and a counted row
    never gets a second duplicate.
    """
    out: set[str] = set()
    for row in rows:
        partner = row.get(spec.of)
        if row.get(spec.counted) is False or partner:
            out.add(row[key])
        if isinstance(partner, str) and partner:
            out.add(partner)
    return out


def pairs(spec: Duplicates, rows: Sequence[Mapping[str, Any]], *, key: str, at: Callable[[Mapping[str, Any]], int],
          order: Callable[[Mapping[str, Any]], tuple], eligible: Callable[[Mapping[str, Any]], bool],
          anchored: Callable[[Mapping[str, Any]], bool]) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """The new one-to-one matches among `rows`, nearest in time first, as `(counted, marked)` in the marked row's time order.

    `at` is a row's time in seconds and `order` its natural key, comparable. Only rows that `eligible` admits, that
    carry a client and that no earlier pair took are matched, and each match holds a row that `anchored` admits, so
    a sweep over consecutive time ranges matches each row in the range that anchors it. Of each pair, the row with
    the larger natural key is the one marked.
    """
    out = taken(spec, rows, key)
    free = sorted((row for row in rows if eligible(row) and _client(spec, row) and row[key] not in out),
                  key=lambda row: (at(row), order(row)))
    candidates = []
    for index, first in enumerate(free):
        for second in free[index + 1:]:
            gap = at(second) - at(first)
            if gap > spec.window_seconds:
                break
            if (_client(spec, first) != _client(spec, second) and (anchored(first) or anchored(second))
                    and same_recording(spec, first, second)):
                candidates.append((gap, at(first), order(first), order(second), first, second))
    candidates.sort(key=lambda candidate: candidate[:4])
    matched, used = [], set()
    for _gap, _at, _first_order, _second_order, first, second in candidates:
        if first[key] in used or second[key] in used:
            continue
        used.update((first[key], second[key]))
        counted, marked = (first, second) if order(first) <= order(second) else (second, first)
        matched.append((counted, marked))
    return sorted(matched, key=lambda pair: (at(pair[1]), order(pair[1])))

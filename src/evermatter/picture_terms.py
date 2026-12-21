"""The words a stored picture is found by, and the label its search hit reads as.

A picture's page holds its file stem as its title and its OCR text as its body. Its album, its
folders, its capture day and its camera sit in frontmatter, which no text lane reads. `terms`
derives one line of them for the lexical rows and the embedding chunks; `label` derives the short
name a hit shows. Both read only the page's own frontmatter and path, and neither is ever written
back to the page.
"""

from __future__ import annotations

import calendar
import datetime as dt
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

#: Moves whenever `terms` derives different words for the same page, so each index mode
#: re-chunks the image pages it already holds (`design.md` D1 of make-pictures-findable).
PICTURE_TERMS_VERSION = 1  # bump `lexstore.SCHEMA_VERSION` with it, or full-text rows keep the old terms

#: The media kind whose pages carry terms and labels: a closed kind of the media registry.
PICTURE_KIND = "image"

_SEPARATOR = " · "


def is_picture(frontmatter: Mapping[str, Any]) -> bool:
    # Case-folded like the catalogue's `file_type`, so the two never disagree about one page.
    media_type = frontmatter.get("media_type")
    return isinstance(media_type, str) and media_type.lower() == PICTURE_KIND


def cut_version(frontmatter: Mapping[str, Any]) -> int:
    """The version a picture page's chunks are cut with, which the index records beside them.

    A scene frame that the retired image tagger touched has its tag chunks' kind recorded too, which a search
    restricted to pictures leaves out (keep-every-slide-change D11). Its cut is `newest_cut`, one above the terms
    version, so a record cut before kinds existed, or with older terms, never equals it. It reads only frontmatter,
    so the store-mode stamp basis names it without the page body.
    """
    from . import find_types

    return cut_of(tagged=find_types.tagger_touched(frontmatter))


def cut_of(*, tagged: bool) -> int:
    """The cut of a picture page, by whether the retired image tagger touched it (`cut_version`)."""
    return newest_cut() if tagged else PICTURE_TERMS_VERSION


def newest_cut() -> int:
    """The newest cut that any picture page records (`cut_version`)."""
    return PICTURE_TERMS_VERSION + 1


def terms(frontmatter: Mapping[str, Any], rel_path: str) -> str:
    """One line of the picture's album names, folder names, capture day and camera; empty for any other page.

    The day comes only from the date the file states (`capture_date`, else `capture_time`). The day
    a file was stored is not the day it was taken, so a picture that states none gets no date words.
    """
    if not is_picture(frontmatter):
        return ""
    words: list[str] = [*_albums(frontmatter), *_folders(frontmatter, rel_path)]
    day = _capture_day(frontmatter)
    if day is not None:
        month = _month_name(day)
        words.extend((day.isoformat(), f"{day.day} {month} {day.year}", f"{month} {day.year}"))
    words.extend(_camera(frontmatter))
    return _SEPARATOR.join(_distinct(words))


def label(frontmatter: Mapping[str, Any], rel_path: str) -> str | None:
    """`<album> · <folder> · 14 Jul 2024 18:02` for a picture, with missing parts left out; None for any other page.

    A picture with no album names its tree instead. The folder is the last folder of its first
    recorded path. The time is the capture time as the file states it, never converted.
    """
    if not is_picture(frontmatter):
        return None
    from . import preserve

    albums = _albums(frontmatter)
    first_path = _collection_paths(frontmatter)[:1]
    folders = (
        PurePosixPath(first_path[0]).parts[:-1] if first_path else preserve.artifact_folders(rel_path)
    )
    parts = [
        albums[0] if albums else preserve.artifact_tree_label(rel_path),
        folders[-1] if folders else None,
        _when(frontmatter),
    ]
    text = _SEPARATOR.join(part for part in parts if part)
    return text or None


def _albums(frontmatter: Mapping[str, Any]) -> list[str]:
    from . import adoption_plan

    return [
        album for mapping in adoption_plan.page_mappings(frontmatter)
        if (album := mapping.get("import_collection"))
    ]


def _collection_paths(frontmatter: Mapping[str, Any]) -> list[str]:
    from . import adoption_plan

    return [
        path for mapping in adoption_plan.page_mappings(frontmatter)
        if (path := mapping.get("collection_path"))
    ]


def _folders(frontmatter: Mapping[str, Any], rel_path: str) -> list[str]:
    """The folders of each recorded collection path, without the file name; an upload's own folders instead."""
    paths = _collection_paths(frontmatter)
    if paths:
        return [folder for path in paths for folder in PurePosixPath(path).parts[:-1]]
    from . import adoption_plan, preserve

    if adoption_plan.page_mappings(frontmatter):
        # An import from outside a collection files the picture by its import, not by an upload's scope.
        return []
    return list(preserve.artifact_folders(rel_path))


def _capture_time(frontmatter: Mapping[str, Any]) -> dt.datetime | None:
    value = frontmatter.get("capture_time")
    if isinstance(value, dt.datetime):
        return value
    if isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _capture_day(frontmatter: Mapping[str, Any]) -> dt.date | None:
    from . import temporal

    stated = temporal.parse(frontmatter.get("capture_date"))
    if stated is not None:
        return stated.day
    moment = _capture_time(frontmatter)
    # The wall-clock day the file states, not the UTC day `temporal` would settle it to.
    return None if moment is None else moment.date()


def _when(frontmatter: Mapping[str, Any]) -> str | None:
    day = _capture_day(frontmatter)
    if day is None:
        return None
    text = f"{day.day} {_month_abbreviation(day)} {day.year}"
    moment = _capture_time(frontmatter)
    if moment is not None and moment.date() == day:
        text += f" {moment.hour:02d}:{moment.minute:02d}"
    return text


def _camera(frontmatter: Mapping[str, Any]) -> list[str]:
    from . import capture_metadata

    return [
        str(value).strip()
        for field in (capture_metadata.CAMERA_MAKE, capture_metadata.CAMERA_MODEL)
        if (value := frontmatter.get(field)) is not None and str(value).strip()
    ]


# English names from the C locale, which this package never changes: a vault in another language
# still matches the ISO form of the day.
def _month_name(day: dt.date) -> str:
    return calendar.month_name[day.month]


def _month_abbreviation(day: dt.date) -> str:
    return calendar.month_abbr[day.month]


def _distinct(words: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for word in words:
        key = word.casefold()
        if word and key not in seen:
            seen.add(key)
            out.append(word)
    return out

"""The release notes file: its one definition, for the release build that writes it and the cell that reads it.

The release build writes `user_release_notes.json` (`scripts/user_notes.py generate`) and the cell
image serves it (`release_notes`). Both import this module, so a change to a key, the version shape or
the date shape reaches the writer and the reader together. The release build loads it by file path
without installing the package, so it imports the standard library only.

The release build also attaches each release's own entry to its GitHub release as `release-notes.json`
(`scripts/release_notes_asset.py`). A separate service, the monthly what's-new digest, reads that file.
So the format is a published contract: any change to it raises `SCHEMA`, and that service must accept
the new schema before a release emits it.
"""

from __future__ import annotations

import datetime
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

SCHEMA = 3
#: What a note is about. The Home page of Evermatter Cloud gives each one a heading (`fix` is its "Smaller fixes").
# nosemgrep: ep-word-set -- schema 3 of the notes file fixes these group keys; an author picks one, and no text is read for them.
GROUPS = ("find", "save", "lists", "media", "apps", "privacy", "speed", "fix")
#: The shape of a version in the file and of a release tag after its `v`: `X.Y.Z`, a field format, not a reading of text.
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")

Version = tuple[int, int, int]


@dataclass(frozen=True)
class Note:
    """One user note: the sentence, the short title that opens it, and one of `GROUPS`.

    `title` and `group` are None for a note written without one.
    """

    title: str | None
    text: str
    group: str | None = None


@dataclass(frozen=True)
class Release:
    """One release that has notes. `released_on` is a `YYYY-MM-DD` date and `notes` are newest first."""

    version: str
    parsed: Version
    released_on: str
    notes: tuple[Note, ...]


def parse_version(text: object) -> Version | None:
    match = _VERSION.fullmatch(text) if isinstance(text, str) else None
    return None if match is None else (int(match[1]), int(match[2]), int(match[3]))


def version_text(version: Version) -> str:
    return ".".join(map(str, version))


def note_object(note: Note) -> dict[str, str | None]:
    """A note as the file and the cell's `whats_new` answer carry it."""
    return {"title": note.title, "text": note.text, "group": note.group}


def document(releases: Iterable[Release]) -> dict:
    """The file's content for `releases`, in the order given."""
    return {
        "schema": SCHEMA,
        "releases": [
            {
                "version": release.version,
                "released_on": release.released_on,
                "notes": [note_object(note) for note in release.notes],
            }
            for release in releases
        ],
    }


def _note(entry: object, version: object) -> Note:
    if not isinstance(entry, dict) or set(entry) != {"title", "text", "group"}:
        raise ValueError(f"release {version} has a note that is not an object with a title, a text and a group")
    title, text, group = entry["title"], entry["text"], entry["group"]
    if not isinstance(text, str) or not text.strip() or not (title is None or isinstance(title, str) and title.strip()):
        raise ValueError(f"release {version} has a note whose text or title is not text")
    if group is not None and group not in GROUPS:
        raise ValueError(f"release {version} has a note with the unknown group {group!r}")
    return Note(title, text, group)


def _release(entry: object) -> Release:
    if not isinstance(entry, dict):
        raise ValueError("a release is not an object")
    version, released_on, notes = entry.get("version"), entry.get("released_on"), entry.get("notes")
    parsed = parse_version(version)
    if parsed is None:
        raise ValueError(f"release version {version!r} is not X.Y.Z")
    try:
        canonical = isinstance(released_on, str) and datetime.date.fromisoformat(released_on).isoformat() == released_on
    except ValueError:
        canonical = False
    if not canonical:
        raise ValueError(f"release {version} has released_on {released_on!r}, not YYYY-MM-DD")
    if not isinstance(notes, list) or not notes:
        raise ValueError(f"release {version} has no notes")
    return Release(version, parsed, released_on, tuple(_note(note, version) for note in notes))


def parse_document(text: str) -> tuple[Release, ...]:
    """The releases in a notes file, newest first. Raises `ValueError` for any content the format does not allow.

    All or nothing: a reader that served the releases it could understand would show people a partial
    list as the whole.
    """
    content = json.loads(text)
    if not isinstance(content, dict) or content.get("schema") != SCHEMA or not isinstance(content.get("releases"), list):
        raise ValueError(f"not a schema {SCHEMA} notes file")
    releases = [_release(entry) for entry in content["releases"]]
    return tuple(sorted(releases, key=lambda release: release.parsed, reverse=True))

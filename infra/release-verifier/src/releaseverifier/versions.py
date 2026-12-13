"""The stable release version, the one SemVer form the qualification record and the release tags share."""

from __future__ import annotations

import re

# This is the record's own version pattern (qualification-record.yaml): a closed format, not a vocabulary.
_STABLE = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")

Version = tuple[int, int, int]


def parse_version(text: str) -> Version | None:
    """Return the parts of a stable X.Y.Z version, or None for any other text (a prerelease, a tag prefix)."""
    match = _STABLE.fullmatch(text)
    if match is None:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def version_key(text: str) -> Version:
    """Return the sort key of a version that an earlier check already proved stable."""
    parsed = parse_version(text)
    if parsed is None:
        raise ValueError(f"{text!r} is not a stable version")
    return parsed

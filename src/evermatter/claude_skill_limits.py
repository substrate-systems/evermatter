"""The skill limits Claude clients set below the skills extension's own, and the provider's authoring limit, read from one
data file.

They are a provider's limits and move when the provider moves them, so they live in
`claude_skill_limits.json`, which names the documentation they came from and the day it was read, and
never in code constants.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files


@dataclass(frozen=True)
class ClientLimits:
    """The documented limits and the audit's estimate of exempt lock filenames.

    `unscanned_suffixes` are the file types the scan neither scans nor counts, `dependency_lock_files`
    the names the audit treats the same way (matched on the base name, case-folded) and
    `blocked_text_folders` the folder names whose text files keep a skill from loading.
    """

    skills_per_server: int
    text_file_bytes: int
    skill_bytes: int
    unscanned_suffixes: frozenset[str]
    lock_file_estimate: str
    dependency_lock_files: frozenset[str]
    blocked_text_folders: frozenset[str]
    #: The most lines a `SKILL.md` body should hold, from the provider's authoring guidance (`authoring` in the file).
    core_body_lines: int


@lru_cache(maxsize=1)
def load() -> ClientLimits:
    """The client's limits, read once; the data file holds the documentation URL and the day it was read."""
    data = json.loads(files("evermatter").joinpath("claude_skill_limits.json").read_text(encoding="utf-8"))
    return ClientLimits(
        skills_per_server=data["skills_per_server"],
        text_file_bytes=data["text_file_bytes"],
        skill_bytes=data["skill_bytes"],
        unscanned_suffixes=frozenset(data["unscanned_suffixes"]),
        lock_file_estimate=data["lock_file_estimate"],
        dependency_lock_files=frozenset(data["dependency_lock_files"]),
        blocked_text_folders=frozenset(data["blocked_text_folders"]),
        core_body_lines=data["authoring"]["core_body_lines"],
    )

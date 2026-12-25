"""What a door states of the vault with a switch of a pack's skills, as `src/packs/switch.rs` and `src/packs/disable.rs`
read it.

It names no status in the engine's code: the one that switches a skill off comes from the registry of statuses, and so
does the class by which a status that somebody set by hand leaves a skill on or off. No command of `save_route` asks for
this state yet, because the core commits once for a save and Python commits a switch in several steps.
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path
from typing import Any

from . import (
    context_catalogue,
    kbdir,
    lifecycle_statuses,
    read_engine_unit_state,
    reserved_paths,
    skill_block,
    skill_files,
    trash_metadata,
    vault_skills,
)
from .domain_packs import canonical, collisions, record, switch
from .read_engine_packs_state import packs_frame_state


def state(vault_root: Path) -> dict[str, Any]:
    """The packs' own part, as the reads of packs have it, and what the switch reads beside it."""
    return {"packs": packs_frame_state(), "switch": {
        "part_fields": [item.name for item in fields(record.PartRecord)],
        "off": switch.off_status(),
        "field": canonical.STATUS_KEY,
        "trash": kbdir.managed_join(trash_metadata.TRASH_SUBPATH) + "/",
        "skills": _skills(Path(vault_root)),
        "names": _names(),
    }}


def _names() -> dict[str, Any]:
    """What `collisions.live_skill_names` asks the catalogue with."""
    return {
        "built": context_catalogue._built_basis(),
        "limit": collisions._MAX_MATCHES,
        "live": [key for key in (None, *sorted(lifecycle_statuses.CLASSES)) if not vault_skills.switched_off(key)],
    }


def _skills(root: Path) -> dict[str, Any]:
    """`skill::Rules`, as the frame of a read has them."""
    return {
        "follow": skill_block.FOLLOW,
        "linked_explicit": skill_block.LINKED_EXPLICIT_ONLY,
        "explicit_only": skill_block.EXPLICIT_ONLY,
        "switched_off": skill_block.SWITCHED_OFF,
        "mode_change": skill_block.MODE_CHANGE,
        "modes": {
            "default": vault_skills.MODE_DEFAULT,
            "explicit": vault_skills.MODE_EXPLICIT_ONLY,
            "agent": vault_skills.MODE_AGENT_ONLY,
            "disabled": vault_skills.MODE_DISABLED,
        },
        "model_key": vault_skills.DISABLE_MODEL_INVOCATION,
        "user_key": vault_skills.USER_INVOCABLE,
        "status_key": vault_skills.STATUS,
        "statuses": read_engine_unit_state.statuses(root),
        "links": skill_block.MAX_LINKS,
        "files": {
            "listed": skill_files.BLOCK_FILES,
            "scanned": skill_files.SCAN_MAX,
            "sniffed": skill_files.SNIFF_BYTES,
            "relations": reserved_paths.RELATIONS_FILE_SUFFIX,
        },
    }

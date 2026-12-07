"""Synthetic vaults for the hints evaluation (automatic layer) and the catalogue timing (task 2.5).

Pages are written as files and the vault is indexed by the product's own code, so the catalogue under test
reads what it reads in production. The process is isolated from any live configuration first.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import run

ENTITY_DIR = "Knowledge Base/Entities/Names"
SOURCE_DIR = "Knowledge Base/Sources"
NOTE_DIR = "Knowledge Base/Notes"


@contextlib.contextmanager
def isolated_vault(tmp: Path) -> Iterator[Path]:
    """An empty vault under `tmp` with its state migrated, inside a process isolated from live configuration.

    The isolation drops every inherited Evermatter setting, which would also drop the engine's own settings
    (model, threads) for a later decode. The environment is therefore put back when the block ends.
    """
    sys.path.insert(0, str(run.REPO / "src"))
    sys.path.insert(0, str(run.REPO / "scripts"))
    saved = dict(os.environ)
    try:
        from _records_measurement_env import clear_inherited, isolate

        clear_inherited()
        vault = tmp / "vault"
        isolate(tmp, vault)
        vault.mkdir(parents=True, exist_ok=True)
        from evermatter import state_migration

        authority = state_migration.assert_offline_migration_authority(source="speech hints evaluation synthetic vault")
        state_migration.migrate_vault_state_offline(vault, authority=authority)
        state_migration.reset_state_resolution_cache_for_tests()
        state_migration.require_vault_state_ready(vault)
        yield vault
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def write_entities(vault: Path, names: list[dict]) -> dict[str, str]:
    """One Entity page per `{"term", "category"}`; the page's title is the name. Returns term -> link target.

    The file name is a slug and the title sits in the front matter: a name can hold characters a file name
    cannot, and the catalogue must still show the name as written.
    """
    targets = {}
    for index, entry in enumerate(names):
        stem = f"e{index:05d}"
        title = json.dumps(entry["term"], ensure_ascii=False)
        _write(
            vault,
            f"{ENTITY_DIR}/{stem}.md",
            f"---\ntype: entity\nentity_type: {entry['category']}\ntitle: {title}\n---\n\n# {entry['term']}\n",
        )
        targets[entry["term"]] = f"{ENTITY_DIR}/{stem}"
    return targets


def write_source(vault: Path, name: str, tags: list[str]) -> str:
    """A Source page carrying channel tags; a note that cites it joins those channels. Returns its link target."""
    _write(vault, f"{SOURCE_DIR}/{name}.md", f"---\ntype: source\ntags: [{', '.join(tags)}]\n---\n\n# {name}\n")
    return f"{SOURCE_DIR}/{name}"


def write_note(vault: Path, name: str, source: str, links: list[str], day: int) -> None:
    """A note that cites `source` and links Entity pages. `day` orders notes: a later number is a newer note."""
    stamp = f"2026-{1 + day // 28 % 12:02d}-{1 + day % 28:02d}"
    body = " ".join(f"[[{target}]]" for target in links)
    _write(
        vault,
        f"{NOTE_DIR}/{name}.md",
        f"---\ntype: research-note\nstatus: active\ncreated: {stamp}\nupdated: {stamp}\n"
        f'sources:\n  - "[[{source}]]"\n---\n\n# {name}\n\n{body}\n',
    )


def rebuild_graph(vault: Path) -> None:
    from evermatter.epistemic_graph import EpistemicGraphIndex

    EpistemicGraphIndex(vault).rebuild_all()

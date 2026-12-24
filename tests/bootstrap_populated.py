"""A vault populated to the design's maximum bound, for the bootstrap byte budgets.

An empty vault understates the always-served core: the core carries vault-derived
blocks that grow with what the vault holds. This builds the worst case those blocks
can reach, so the ceiling is asserted against it and not against a best case.

The blocks and what bounds them in the core and sections:

- `due_state`: built here from more rows than `due_state.TOP_LIMIT` with long refs and
  every category present; the core serves a counts summary of at most 300 bytes.
- `latency`: every watched (tool, deep) pair breaches for the calling client, and every
  sub-second command has an open item, the longest name first.
  Compact and session rows carry the advisory fields; full and diagnostics rows
  retain `DOMINANT_SPANS` spans. The core carries only `LATENCY_POINTER`.
- custom entity types: nothing in the code caps their count, so `CUSTOM_ENTITY_TYPES` is
  a stated bound (32, well over the 12 keys the `vocabulary` section lists, so its cap
  is exercised); the core lists none and points at the `vocabulary` section.
- recent vocabulary: each registry that teaches a description has one full list of
  promotions with descriptions at the display limit.
"""

from __future__ import annotations

import pathlib
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from evermatter import (
    due_state,
    entity_types,
    latency_watch,
    lifecycle_statuses,
    note_types,
    relation_registry,
    semantic_language_registry,
)
from evermatter.governance.principal import library_scope
from evermatter.vocabulary import registry, registry_specs
from evermatter.vocabulary.bootstrap import NEW_KEYS

CUSTOM_ENTITY_TYPES = 32
LONG_REF = "Knowledge Base/Predictions/" + "a-long-prediction-title-that-is-realistic-" * 2 + "2026-09-30"
PROMOTED_DESCRIPTION = ("A synthetic description for this entry. " + "🧭" * 120)[:119] + "."


def _promotions(root: pathlib.Path) -> None:
    language = semantic_language_registry
    cases = (
        (relation_registry.SPEC, "extensions", "vault.sample", {"parent": "relates_to"}),
        (language.KIND_SPEC, "kinds", "fixture_kind_", {}),
        (language.CATEGORY_SPEC, "categories", "fixture_category_", {}),
        (note_types.SPEC, "entries", "fixture-note-", {"parent": "insight"}),
        (lifecycle_statuses.SPEC, "entries", "fixture-status-", {"attributes": {"class": "live"}}),
    )
    listed = registry_specs()
    with library_scope():
        for spec, field, prefix, attributes in cases:
            if spec.name not in listed:
                continue
            snapshot = registry.load(spec, root)
            document = spec.adapter.document(snapshot.overlay_text)
            entries = {
                f"{prefix}{index}": {**attributes, "description": PROMOTED_DESCRIPTION}
                for index in range(NEW_KEYS)
            }
            if spec == note_types.SPEC:
                for index, entry in enumerate(entries.values()):
                    entry["attributes"] = {"folder": f"Notes/Fixture Notes {index}"}
            document[field].update(entries)
            typed = spec.adapter.parse_document(document)
            assert entries.keys() <= spec.adapter.entries(typed).keys()
            registry.commit(
                spec, root, spec.adapter.render(document), operation="save", why="Fill the teaching fixture.",
                before_hash=snapshot.content_hash, previous=snapshot.overlay_text, added=tuple(entries),
            )


def populated_root() -> pathlib.Path:
    """A vault with `CUSTOM_ENTITY_TYPES` custom entity types registered."""
    root = pathlib.Path(tempfile.mkdtemp())
    (root / "Knowledge Base").mkdir()
    proposal = {
        "schema_version": 1,
        "entity_types": {
            f"custom-entity-type-{index:05d}"[:24]: {
                "folder": f"Custom Folder {index}",
                "label": f"Custom Type {index}",
                "aliases": [],
                "capture_guidance": "A stable recurring identity of this kind.",
            }
            for index in range(CUSTOM_ENTITY_TYPES)
        },
    }
    entity_types.save_registry(root, proposal, expected_hash=None, observed_ids=())
    _promotions(root)
    return root


def maximal_due_state() -> dict:
    rows = [
        {
            "category": category,
            "ref": f"{LONG_REF}-{index}",
            "fingerprint": f"{index:024x}",
            "due_since": "2026-09-01",
        }
        for index, category in enumerate(due_state.PROJECTION_CATEGORIES * 4)
    ]
    block = due_state.block(rows)
    assert block is not None and len(block["top"]) == due_state.TOP_LIMIT
    # A list from before the last change, while the projection behind it is rebuilt.
    return {**block, "incomplete": due_state.REBUILDING, "as_of": "2026-09-01T08:30Z"}


def _maximal_items() -> list[dict]:
    """Two open items for every sub-second command, each figure at its widest."""
    rows = []
    for command in sorted(latency_watch.sub_second_commands(), key=len, reverse=True):
        for implementation in ("fallback", "core"):
            row = {
                "command": command, "public": "inspect_memory", "deep": False, "startup": True,
                "implementation": implementation, "longest_stage": "recall.working_set.catalogue.graph",
                "work_ms": 99_999, "waiting_ms": 99_999, "last_good_release": "9999.99.99",
                "last_good_implementation": "python", "since": "9999-12-31T23:59:59+00:00",
                "since_calls": 999_999, "since_slow": 999_999,
                "unjudged": "the last 60 counted calls had no such call", "counting": True,
                "calls": latency_watch.BLOCK_CALLS, "slow": latency_watch.BLOCK_CALLS, "limit_ms": 5000,
            }
            rows.append(row | {"verdict": "slow", "open": True, "says": latency_watch._says(row)})
    return rows


def maximal_latency(*, full: bool = False) -> list[dict]:
    watch = latency_watch.reset(started_at=0.0, clock=lambda: 1_000_000.0)
    names = [f"recall.stage.span-name-{index}" for index in range(latency_watch.DOMINANT_SPANS + 3)]
    for tool in sorted(latency_watch.WATCHED_TOOLS):
        for deep in (False, True):
            for _ in range(latency_watch.MIN_SAMPLES + 5):
                watch.observe(
                    tool=tool,
                    client="claude-code",
                    deep=deep,
                    total_ms=90_000.0,
                    spans=[{"name": name, "ms": 10_000.0 + index} for index, name in enumerate(names)],
                    at=999_990.0,
                )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(latency_watch, "open_items", _maximal_items)
        rows = latency_watch.bootstrap_block("claude-code", now=1_000_000.0, full=full)
    latency_watch.reset()
    assert rows
    return rows


@contextmanager
def populated_blocks() -> Iterator[None]:
    """Serve the maximal `due_state` and `latency` blocks to `op_bootstrap`."""
    from evermatter import commands

    block = maximal_due_state()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(due_state, "served", lambda *a, **k: block)
        patch.setattr(commands, "_bootstrap_latency_block", maximal_latency)
        yield

"""A token or fold manifest sealed by a later release carries `evermatter_version` (design D8, release one)."""

from __future__ import annotations

import base64
import datetime as dt
import json

import pytest

from evermatter import compiled_history, episode_fold, semantic_writes


def _manifest(key: str) -> dict:
    digest = "a" * 64
    return {
        "episode_key": "episode",
        "folder": "folder",
        "head": {"path": "head.md", "hash": digest},
        "now": "2030-01-01T00:00:00+00:00",
        "actor": {"audience": "owner", "surface": "cli"},
        key: "1.0.0",
        "revisions": [{"path": "old.md", "hash": digest, "entry": {}}],
        "own_pages": [],
    }


@pytest.mark.parametrize("key", ["exomem_version", "evermatter_version"])
def test_a_fold_entry_keeps_the_key_it_was_sealed_with(tmp_path, key):
    _, text = compiled_history.plan_fold_entry(
        tmp_path, head_path="head.md", head_source="head", revision_path="old.md", revision_source="old",
        at=dt.datetime(2030, 1, 1, tzinfo=dt.UTC), actor={"audience": "owner", "surface": "cli"},
        exomem_version="1.0.0", version_key=key,
    )

    other = "evermatter_version" if key == "exomem_version" else "exomem_version"
    assert key in text and other not in text


@pytest.mark.parametrize("key", ["exomem_version", "evermatter_version"])
def test_the_manifest_check_takes_either_key(key):
    manifest = _manifest(key)
    manifest["revisions"] = [{
        "path": "Knowledge Base/Sources/old.md", "hash": "a" * 64, "order": "1", "pinned": True,
        "entry": {"path": "Knowledge Base/Sources/entry.md", "hash": "a" * 64, "at": "2030"},
        "trash": None,
    }]
    manifest["head"]["path"] = "Knowledge Base/Sources/head.md"

    assert episode_fold._manifest(manifest, "where")[key] == "1.0.0"


def test_a_manifest_with_both_keys_is_refused():
    with pytest.raises(Exception, match="not a sealed fold manifest"):
        episode_fold._manifest({**_manifest("exomem_version"), "evermatter_version": "1.0.0"}, "where")


def _token(**versions: str) -> str:
    payload = {
        "version": 1, "transition_id": "00000000-0000-4000-8000-000000000000", "operation": "edit",
        "path": "note.md", "before_hash": "a", "after_hash": "b", **versions,
    }
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


@pytest.mark.parametrize("key", ["exomem_version", "evermatter_version"])
def test_a_transition_token_takes_either_key(key):
    assert semantic_writes._decode_existing_transition_token(_token(**{key: "1.0.0"}))[key] == "1.0.0"


def test_a_token_with_both_keys_is_refused():
    with pytest.raises(semantic_writes.SemanticWriteError):
        semantic_writes._decode_existing_transition_token(_token(exomem_version="1", evermatter_version="1"))

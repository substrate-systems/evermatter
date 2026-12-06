"""Static checks for the published MCP Registry artifact."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_server_description_obeys_registry_length_contract() -> None:
    manifest = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))

    assert 1 <= len(manifest["description"]) <= 100


def test_registry_remote_is_the_cloud_plugin_resource() -> None:
    # The Cloud address is defined once, in the Cloud plugin definition; the registry entry
    # repeats it because server.json is a static file that the publisher reads as is.
    manifest = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text(encoding="utf-8"))

    assert [remote["url"] for remote in manifest["remotes"]] == [definition["resource"]]

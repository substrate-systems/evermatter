from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import textwrap
import tomllib
import zipfile
from pathlib import Path

import pytest

from evermatter import (
    client_config,
    cloud_plugin_tools,
    cloud_plugins,
    directory_edition,
    install_hook,
    openai_edition,
    package_skills,
    workflow_skills,
)
from evermatter._hooks import evermatter_retrieve_nudge as retrieve
from evermatter.public_artifact_privacy import assert_public_artifacts_clean

ROOT = Path(__file__).resolve().parents[1]


def test_directory_starters_ship_from_the_shared_product_definition(tmp_path: Path) -> None:
    # Catch a generator dropping the public starters while its source looks complete.
    cloud_plugins.build_packages(ROOT, tmp_path)
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    manifest = json.loads((tmp_path / "openai/plugin.json").read_text())
    interface = manifest["extensions"]["com.openai"]["interface"]
    assert interface["shortDescription"] == definition["short_description"]
    # The portal reviewer reads this text and asks whether the product records other people.
    assert interface["longDescription"] == f"{definition['description']}\n\n{definition['recordings']}"
    assert manifest["extensions"]["com.openai"]["publication"]["release_notes"] == (
        definition["release_notes"]["openai"]
    )
    assert (
        manifest["extensions"]["com.openai"]["interface"]["defaultPrompt"]
        == definition["default_prompts"]
    )
    for edition in ("claude", "claude-hooks", "openai"):
        readme = (tmp_path / edition / "README.md").read_text()
        for prompt in definition["default_prompts"]:
            assert prompt in readme
        assert definition["description"] in readme
        assert definition["release_notes"][edition] in readme


def test_claude_directory_manifest_declares_privacy_policy(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    with zipfile.ZipFile(tmp_path / "claude.zip") as archive:
        manifest = json.loads(archive.read(".claude-plugin/plugin.json"))
        assert manifest["privacyPolicyUrl"] == definition["privacy"]


def test_claude_directory_links_and_icon_are_complete(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    with zipfile.ZipFile(tmp_path / "claude.zip") as archive:
        manifest = json.loads(archive.read(".claude-plugin/plugin.json"))
        # The directory takes the names, a one-line description, the author and the links; the
        # readme holds the long text and `.mcp.json` the server address.
        assert manifest["displayName"] == definition["display_name"]
        assert manifest["name"] == definition["name"]
        assert manifest["description"] == definition["one_liner"]
        for field, key in (
            ("privacyPolicyUrl", "privacy"),
            ("supportUrl", "support"),
            ("documentationUrl", "documentation"),
            ("termsOfServiceUrl", "terms"),
        ):
            assert manifest[field] == definition[key]
        # Claude's directory takes a square PNG or JPEG of 512 to 2048 px under 2 MB, not SVG.
        # The review flags an icon that sits in two places, so the archive holds it once.
        assert manifest["icon"] == "./.claude-plugin/icon.png"
        assert not [name for name in archive.namelist() if name.startswith("assets/")]
        data = archive.read(".claude-plugin/icon.png")
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    assert width == height and 512 <= width <= 2048
    assert len(data) < 2 * 1024 * 1024
    assert data == (ROOT / "plugins/cloud/assets/icon.png").read_bytes()
    # Every edition with a Claude manifest keeps the one icon at the same path.
    for edition in ("claude-hooks", "claude-connector-hooks", "grok"):
        assert not (tmp_path / edition / "assets").exists()
        assert (tmp_path / edition / ".claude-plugin/icon.png").read_bytes() == data


def test_public_readmes_explain_data_handling_and_all_product_links(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    for edition in ("claude", "claude-hooks", "openai"):
        readme = (tmp_path / edition / "README.md").read_text()
        for key in ("privacy", "terms", "support", "documentation"):
            assert definition[key] in readme
        assert "Data handling" in readme
        assert "OAuth" in readme
        assert "recall_context" in readme
        assert "hooks" in readme.lower()


def test_claude_readme_discloses_content_free_hook_observability(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    readme = (tmp_path / "claude-hooks/README.md").read_text()
    assert "Hook logs contain metadata only" in readme
    assert "not prompt or assistant snippets" in readme


def test_claude_cloud_hooks_use_canonical_bytes_and_native_mcp_binding(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    with zipfile.ZipFile(tmp_path / "claude-hooks.zip") as archive:
        manifest = json.loads(archive.read(".claude-plugin/plugin.json"))
        # Default hooks/hooks.json is loaded once, never also declared inline.
        assert "hooks" not in manifest
        hooks = json.loads(archive.read("hooks/hooks.json"))["hooks"]
        # Unused shell launchers contain computed paths that block directory validation.
        assert not any(
            name.startswith("hooks/") and name.endswith(".sh") for name in archive.namelist()
        )
        assert set(hooks) == {
            "UserPromptSubmit",
            "PostToolUse",
            "Stop",
            "PreCompact",
            "SessionEnd",
            "SessionStart",
        }
        for event, groups in hooks.items():
            for group in groups:
                for handler in group["hooks"]:
                    assert handler["command"] == "python3"
                    args = handler["args"]
                    script = args[0].removeprefix("${CLAUDE_PLUGIN_ROOT}/")
                    assert script.endswith(".py")
                    assert (
                        archive.read(script)
                        == (ROOT / "src/evermatter/_hooks" / Path(script).name).read_bytes()
                    )
                    assert args[1:5] == [
                        "--client",
                        "claude",
                        "--hook-home-env",
                        "CLAUDE_PLUGIN_DATA",
                    ]
                    if event in {"Stop", "UserPromptSubmit", "PostToolUse"}:
                        # The account's level, never this machine's setting or the default.
                        own = ["--level-tools", "mcp__plugin_evermatter_evermatter__"]
                        assert args[5:] == [
                            "--activation-mode", "mcp", "--account-level", *(own if event == "PostToolUse" else [])
                        ]
        for filename in (
            "evermatter_retrieve_nudge.py",
            "evermatter_capture_nudge.py",
            "evermatter_continuation_checkpoint.py",
            "evermatter_tool_result.py",
        ):
            assert (
                archive.read("hooks/" + filename)
                == (ROOT / "src/evermatter/_hooks" / filename).read_bytes()
            )
    for unhooked in ("claude.zip", "openai.zip"):
        with zipfile.ZipFile(tmp_path / unhooked) as archive:
            assert not any(name.startswith("hooks/") for name in archive.namelist())


@pytest.fixture(scope="module")
def codex_build(tmp_path_factory: pytest.TempPathFactory) -> Path:
    # Every edition is built here; the Antigravity, Grok and disclosure tests read it too.
    output = tmp_path_factory.mktemp("codex-build")
    cloud_plugins.build_packages(ROOT, output)
    return output


def test_codex_edition_carries_the_cloud_server_skills_and_hooks(codex_build: Path) -> None:
    # Catch Codex users getting the Cloud tools without the hooks that make recall and saves automatic.
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    package = codex_build / "codex-hooks"
    manifest = json.loads((package / ".codex-plugin/plugin.json").read_text())
    assert manifest["skills"] == "./skills/" and manifest["mcpServers"] == "./.mcp.json"
    assert "hooks" not in manifest  # the default hooks/hooks.json loads once
    assert json.loads((package / ".mcp.json").read_text()) == {
        "mcpServers": {"evermatter": {"type": "http", "url": definition["resource"]}}
    }
    assert {path.name for path in (package / "skills").iterdir()} == {
        path.name for path in (codex_build / "claude-hooks/skills").iterdir()
        if path.name != "evermatter-curate"  # The tool list of OpenAI's apps has no tool for that work.
    }
    hooks = json.loads((package / "hooks/hooks.json").read_text())["hooks"]
    assert set(hooks) == {"UserPromptSubmit", "PostToolUse", "Stop", "PreCompact", "SessionStart"}
    for event, groups in hooks.items():
        for group in groups:
            for handler in group["hooks"]:
                script = re.search(r"hooks/(\w+\.py)", handler["command"]).group(1)
                # Two scripts take the words of the tool list that Codex gets; tests/test_openai_edition.py holds those.
                assert ((package / "hooks" / script).read_bytes() == (
                    ROOT / "src/evermatter/_hooks" / script
                ).read_bytes()) == (script not in openai_edition._HOOK_WORDS)
                assert "--client codex --hook-home-env PLUGIN_DATA" in handler["command"]
                assert handler["commandWindows"].startswith("py -3 ")
                assert ("--activation-mode mcp --account-level" in handler["command"]) == (
                    event in {"UserPromptSubmit", "PostToolUse", "Stop"}
                )
    assert hooks["PostToolUse"][0]["matcher"] == client_config.TOOL_RESULT_MATCHER


def test_the_self_hosted_archive_keeps_the_machines_own_level() -> None:
    # That archive serves a vault on the person's own machine, whose configuration file holds the level.
    with zipfile.ZipFile(ROOT / "src/evermatter/_plugins/claude-server.zip") as archive:
        hooks = archive.read("hooks/hooks.json").decode()
        readme = archive.read("README.md").decode()
    assert '"--activation-mode"' in hooks and "--account-level" not in hooks
    assert "the level in this machine's Evermatter settings, or `balanced`" in readme


@pytest.mark.parametrize("edition", ["claude-server", "antigravity-server"])
def test_a_packaged_edition_leaves_its_hook_scripts_to_the_server(edition: str) -> None:
    """Catches two branches that edit a hook script and conflict on the committed archive."""
    with zipfile.ZipFile(ROOT / f"src/evermatter/_plugins/{edition}.zip") as archive:
        scripts = [name for name in archive.namelist() if cloud_plugins.own_script(name) is not None]
        assert scripts == [name for name in archive.namelist() if name.endswith(".py")] != []
        for name in scripts:
            assert archive.read(name) == b"", name
            assert cloud_plugins.own_script(name) == (ROOT / "src/evermatter/_hooks" / name.rpartition("/")[2]).read_bytes()


def test_codex_readme_names_the_pinned_install_and_the_retrust_step(codex_build: Path) -> None:
    release = (codex_build / "codex-hooks/.codex-plugin/plugin.json").read_text()
    version = json.loads(release)["version"]
    readme = (codex_build / "codex-hooks/README.md").read_text()
    assert (
        f"codex plugin marketplace add substrate-systems/evermatter --ref v{version} "
        "--sparse .agents/plugins --sparse plugins/cloud/generated/codex-hooks"
    ) in readme
    # An update leaves all five hooks untrusted, so the update steps end on the trust step.
    assert "codex plugin marketplace remove evermatter" in readme
    assert "/hooks" in readme and "return as untrusted after an update" in readme
    assert "without lifecycle hooks" not in readme
    # The directory edition stays hook-free. It names no other edition: this one's setup is announced only
    # after its real-client proof.
    directory = (codex_build / "openai/README.md").read_text()
    assert "without lifecycle hooks" in directory and "codex-hooks" not in directory
    # OpenAI's rules on restricted data hold in the tool list of its apps, so both packages state them with no exception.
    for edition in ("openai", "codex-hooks"):
        for name in ("evermatter/references/engagement.md", "evermatter/references/page-types.md", "evermatter-capture/SKILL.md"):
            text = " ".join((codex_build / edition / "skills" / name).read_text().split())
            assert "Never keep a payment card, password" in text and "also when the person asks" in text
            assert "Codex and every other app follow that request" not in text and "Only the ChatGPT app" not in text


def test_codex_marketplace_entry_and_the_local_hook_skip_follow_the_built_plugin() -> None:
    # The install-hook skip reads the plugin's key from Codex's config, so a rename of the built
    # plugin or its marketplace has to move that key too.
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    marketplace = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
    (entry,) = marketplace["plugins"]
    assert entry["source"] == {"source": "local", "path": "./plugins/cloud/generated/codex-hooks"}
    manifest = json.loads(
        (ROOT / "plugins/cloud/generated/codex-hooks/.codex-plugin/plugin.json").read_text()
    )
    assert entry["name"] == manifest["name"]
    assert marketplace["name"] == definition["codex_marketplace"]["name"]
    key = f"{manifest['name']}@{marketplace['name']}"
    assert client_config.ours_plugin_id(key, install_hook._CODEX_HOOK_PLUGIN_NAMES)


def test_antigravity_edition_carries_the_server_the_rule_and_the_hooks(
    codex_build: Path,
) -> None:
    # Catch an Antigravity install that connects the tools but loses the rule or a hook, or whose
    # hooks never match the tool names Antigravity gives an Evermatter tool.
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    package = codex_build / "antigravity"
    manifest = json.loads((package / "plugin.json").read_text())
    # plugin.json takes no field outside Antigravity's schema, and the build checks the description.
    assert set(manifest) <= {
        "$schema", "name", "displayName", "version", "description", "disabled", "logo",
        "suggestedPrompts", "skills", "author", "homepage", "repository", "license", "keywords",
        "extensions",
    }  # fmt: skip
    assert manifest["name"] == definition["name"] and len(manifest["suggestedPrompts"]) <= 3
    assert (package / manifest["logo"]).read_bytes() == (
        ROOT / "plugins/cloud/assets/icon.png"
    ).read_bytes()
    config = json.loads((package / "mcp_config.json").read_text())["mcpServers"]
    assert set(config) == {definition["server_key"]}
    server = config[definition["server_key"]]
    assert server["serverUrl"] == definition["resource"]
    assert server["tools"] == {name: {"eager": True} for name in cloud_plugin_tools.tool_names()}
    rule = (package / "rules/AGENTS.md").read_text()
    assert rule.startswith(retrieve.MCP_ACTIVATION_RULE)
    assert "The user's own Antigravity rules, skills and settings come before this text" in rule
    hooks = json.loads((package / "hooks.json").read_text())
    events = {event: handlers for entry in hooks.values() for event, handlers in entry.items()}
    assert set(events) == {"PreInvocation", "PostToolUse", "Stop"}
    (group,) = events["PostToolUse"]
    # The plugin's server is namespaced by the plugin name, which starts with this prefix.
    assert re.fullmatch(group["matcher"], f"mcp_evermatter_evermatter_{cloud_plugin_tools.tool_names()[0]}")
    assert re.fullmatch(group["matcher"], "call_mcp_tool")  # a tool that the client loaded on demand
    assert not re.fullmatch(group["matcher"], "mcp_other_server_search")
    # These two take a flat list of handlers, and hook commands start in the plugin root.
    for handler in (*events["PreInvocation"], *group["hooks"], *events["Stop"]):
        assert handler["command"].startswith("python3 ./scripts/evermatter_hook_start.py evermatter_")
        script = handler["command"].split()[2] + ".py"
        assert (package / "scripts" / script).read_bytes() == (
            ROOT / "src/evermatter/_hooks" / script
        ).read_bytes()
        assert "--client antigravity --activation-mode mcp --account-level" in handler["command"]
        assert handler["command"].endswith(
            " --account-level --level-tools mcp_evermatter_evermatter_"
        ) == (script == "evermatter_tool_result.py")
    assert {path.name for path in (package / "scripts").iterdir()} >= {
        "evermatter_hook_start.py",
        "evermatter_continuation_checkpoint.py",  # every hook loads it as a sibling
        "evermatter_retrieve_nudge.py",  # the Stop hook asks it whether a person typed the turn
    }
    with zipfile.ZipFile(codex_build / "antigravity.zip") as archive:
        assert archive.read("rules/AGENTS.md") == (package / "rules/AGENTS.md").read_bytes()


def _sections(markdown: str) -> dict[str, str]:
    """The text of each `## ` section by its heading."""
    return {m[1]: m[2].strip() for m in re.finditer(r"(?ms)^## (.*?)\n(.*?)(?=^## |\Z)", markdown)}


def test_antigravity_core_skill_fits_the_client_and_loses_no_text(codex_build: Path) -> None:
    # Antigravity cuts a preloaded skill body at 24,000 bytes, so an agent would miss the rules past that point.
    # A section that leaves the body has to arrive whole in the file that the body names in its place.
    core = codex_build / "antigravity/skills/evermatter"
    shipped = codex_build / "grok/skills/evermatter"
    text = (core / "SKILL.md").read_text()
    assert len(text.split("\n---\n", 1)[1].strip().encode()) <= 24_000
    whole, body = _sections((shipped / "SKILL.md").read_text()), _sections(text)
    assert list(body) == list(whole)
    moved = {}
    for heading, section in whole.items():
        if body[heading] == section:
            continue
        name = re.match(r"Read `references/([\w-]+\.md)` (?:when|before) ", body[heading])[1]
        moved[name] = (core / "references" / name).read_text()
        assert moved[name] == f"# {heading}\n\n{section.replace('](references/', '](')}\n"
    assert moved.keys().isdisjoint(path.name for path in (shipped / "references").iterdir())
    # What every turn needs stays in the body.
    assert {"Loading the tools", "Portable operating rules", "Proactive engagement", "Recall loop"} <= {
        heading for heading, section in whole.items() if body[heading] == section
    }
    for folder, page in ((core, text), *((core / "references", page) for page in moved.values())):
        for link in re.findall(r"\]\(([\w./-]+\.md)", page):
            assert (folder / link).is_file(), link
    # Nothing else in the edition's skills differs from the other editions.
    files = {path.relative_to(core.parent) for path in core.parent.rglob("*") if path.is_file()}
    for relative in files - {Path("evermatter/SKILL.md"), *(Path("evermatter/references", name) for name in moved)}:
        assert (core.parent / relative).read_bytes() == (shipped.parent / relative).read_bytes(), relative


def test_antigravity_build_refuses_a_skill_body_past_the_client_limit(tmp_path: Path) -> None:
    skill = tmp_path / "long/SKILL.md"
    skill.parent.mkdir()
    # Counted as `agy plugin validate` counts: bytes, without the front matter and the blank lines around the body.
    skill.write_text("---\nname: long\n---\n\n" + "\u00e9" * 12_000 + "\n", encoding="utf-8")
    cloud_plugins._validate_antigravity_skill_bodies(tmp_path)
    skill.write_text("---\nname: long\n---\n\n" + "\u00e9" * 12_000 + "x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="long has a body of 24001 bytes"):
        cloud_plugins._validate_antigravity_skill_bodies(tmp_path)


def test_antigravity_readme_names_versions_and_what_to_remove_first(codex_build: Path) -> None:
    readme = (codex_build / "antigravity/README.md").read_text()
    version = json.loads((codex_build / "antigravity/plugin.json").read_text())["version"]
    assert "CLI 1.5.22" in readme and "App 2.38" in readme
    assert "`~/.gemini/config/rules/evermatter.md`" in readme  # remove an earlier rule file first
    assert f"release `v{version}`" in readme and "agy plugin install" in readme
    assert "no Antigravity hooks" not in readme and "Below `maximal`" not in readme
    assert "not been tested in the App" in readme and "`EVERMATTER_CAPTURE_NUDGE_DISABLE=1`" in readme


def test_grok_edition_carries_the_server_the_skills_and_the_hooks(codex_build: Path) -> None:
    # Catch a Grok Build install whose hooks cannot find their scripts or its state folder.
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    package = codex_build / "grok"
    manifest = json.loads((package / ".claude-plugin/plugin.json").read_text())
    assert manifest["name"] == definition["name"] and "hooks" not in manifest
    assert json.loads((package / ".mcp.json").read_text()) == {
        "mcpServers": {definition["server_key"]: {"type": "http", "url": definition["resource"]}}
    }
    assert {path.name for path in (package / "skills").iterdir()} == {
        path.name for path in (codex_build / "claude-hooks/skills").iterdir()
    }
    hooks = json.loads((package / "hooks/hooks.json").read_text())["hooks"]
    assert set(hooks) == {"UserPromptSubmit", "PostToolUse", "Stop"}
    (group,) = hooks["PostToolUse"]
    assert re.fullmatch(group["matcher"], f"{definition['server_key']}__search_memory")
    for handler in (*group["hooks"], *hooks["Stop"][0]["hooks"], *hooks["UserPromptSubmit"][0]["hooks"]):
        script = re.search(r"hooks/(\w+\.py)", handler["command"]).group(1)
        assert (package / "hooks" / script).read_bytes() == (
            ROOT / "src/evermatter/_hooks" / script
        ).read_bytes()
        own = " --level-tools evermatter__" if script == "evermatter_tool_result.py" else ""
        assert handler["command"].endswith(
            f"--client grok --hook-home-env GROK_PLUGIN_DATA --activation-mode mcp --account-level{own}"
        )
        assert handler["command"].startswith('python3 "$GROK_PLUGIN_ROOT/hooks/')
    version = manifest["version"]
    readme = (package / "README.md").read_text()
    assert (
        f"grok plugin install substrate-systems/evermatter@v{version}"
        "#plugins/cloud/generated/grok --trust"
    ) in readme
    assert "/hooks-trust" in readme  # an untrusted folder runs no plugin hooks, and the client says nothing
    assert "Below `maximal`" in readme and "the hooks ask for nothing" in readme
    # Grok Build also runs the hooks of Claude Code, so a local install would ask twice.
    steps = readme.split("## Getting started")[1].split("\n## ")[0]
    assert "install-hook --client claude --uninstall" in steps and "[compat.claude]" in steps
    # A marketplace file would offer an install that no tag pins.
    assert not (ROOT / ".grok-plugin").exists()


def test_every_edition_discloses_the_tools_that_change_the_account_and_the_recordings_rule(
    codex_build: Path,
) -> None:
    # Catch a directory listing that tells a reviewer nothing about the tools that send, delete or
    # change access, or about recordings, which two reviews flagged. The lines come from the hints.
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    tools = cloud_plugin_tools.cloud_tools()
    changing = [tool.name for tool in tools if not tool.read_only]
    assert {"create_note", "edit_note", "save_source", "upload_files", "manage_memory"} <= set(
        changing
    )
    assert not {"search_memory", "read_page", "read_instructions"} & set(changing)
    for edition in (
        "claude", "claude-hooks", "claude-connector-hooks", "openai", "codex-hooks",
        "antigravity", "grok",
    ):  # fmt: skip
        readme = (codex_build / edition / "README.md").read_text()
        section = readme.split("## What the tools do")[1].split("\n## ")[0]
        listed = re.findall(r"^- `(\w+)` ", section, flags=re.MULTILINE)
        own = "openai" if edition in ("openai", "codex-hooks") else "full"
        assert listed == [tool.name for tool in cloud_plugin_tools.cloud_tools(own) if not tool.read_only], edition
        assert definition["recordings"] in readme, edition
    section = (codex_build / "claude/README.md").read_text().split("## What the tools do")[1]
    assert re.search(r"- `edit_note` .*can overwrite, supersede or delete", section)
    # The shared phrase must hold for a tool that deletes only what was never saved.
    assert "delete saved content" not in section
    assert re.search(r"- `save_source` .*can send data to or fetch data from outside", section)
    assert re.search(r"- `manage_memory` .*sharing, imports.*connections.*exports", section)
    # Each line starts with what the tool does, in the words that the server sends for it.
    by_name = {tool.name: tool for tool in tools}
    rows = dict(re.findall(r"^- `(\w+)` \([^)]*\): (.+)$", section, flags=re.MULTILINE))
    assert set(rows) == set(changing)
    for name in set(changing) - set(definition["tool_lines"]):
        assert rows[name].startswith(by_name[name].does.rstrip(".")), name
    for name, line in definition["tool_lines"].items():
        assert rows[name].startswith(line.rstrip(".")), name
    # The manifests: OpenAI's long description carries the recordings paragraph, Claude's has no room for it.
    openai = json.loads((codex_build / "openai/plugin.json").read_text())["extensions"]["com.openai"]
    assert definition["recordings"] in openai["interface"]["longDescription"]
    claude = json.loads((codex_build / "claude/.claude-plugin/plugin.json").read_text())
    assert definition["recordings"] not in claude["description"] and len(claude["description"]) <= 500


@pytest.mark.parametrize("argument", [0, 1], ids=["line", "note"])
@pytest.mark.parametrize("name", ["no_such_tool", "search_memory"], ids=["gone", "only reads"])
def test_a_listing_claim_for_a_tool_that_the_listing_lacks_is_refused(name: str, argument: int) -> None:
    # A renamed tool must not leave a claim about it in a listing.
    claims: list[dict[str, str]] = [{}, {}]
    claims[argument] = {name: "sends mail"}
    with pytest.raises(ValueError, match=name):
        cloud_plugin_tools.disclosure_lines(*claims)


def test_connector_edition_adds_hooks_to_an_existing_connection_without_a_server(
    tmp_path: Path,
) -> None:
    # An account that already connects Evermatter (a self-hosted server, a separate
    # connector) must get the hooks without a second server bound to Evermatter Cloud.
    cloud_plugins.build_packages(ROOT, tmp_path)
    with zipfile.ZipFile(tmp_path / "claude-connector-hooks.zip") as connector:
        names = set(connector.namelist())
        assert ".mcp.json" not in names
        assert "mcpServers" not in json.loads(connector.read(".claude-plugin/plugin.json"))
        with zipfile.ZipFile(tmp_path / "claude-hooks.zip") as hooked:
            shared = {
                name for name in hooked.namelist() if name.startswith(("hooks/", "skills/"))
            }
            assert any(name.startswith("hooks/") for name in shared)
            assert any(name.startswith("skills/") for name in shared)
            assert shared <= names
            for name in shared - {"hooks/hooks.json"}:
                assert connector.read(name) == hooked.read(name)
            # The one difference: the hooked edition names its own server's tools, and this one has none.
            registered, own = (json.loads(archive.read("hooks/hooks.json")) for archive in (connector, hooked))
            arguments = own["hooks"]["PostToolUse"][0]["hooks"][0]["args"]
            assert arguments[-2] == "--level-tools"
            del arguments[-2:]
            assert registered == own
        manifest = json.loads(connector.read(".claude-plugin/plugin.json"))
    marketplace = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    listed = {entry["name"]: entry["source"] for entry in marketplace["plugins"]}
    assert listed[manifest["name"]] == "./plugins/cloud/generated/claude-connector-hooks"
    hooked_manifest = json.loads(
        (ROOT / "plugins/cloud/generated/claude-hooks/.claude-plugin/plugin.json").read_text()
    )
    # A person picks between the account and self-hosted editions by these labels.
    assert manifest["name"] != hooked_manifest["name"]
    assert manifest["displayName"] != hooked_manifest["displayName"]
    assert manifest["description"] != hooked_manifest["description"]


def test_claude_directory_edition_ships_only_admitted_files(tmp_path: Path) -> None:
    # Catch the directory edition regaining a command hook or a script, which the directory refuses from an
    # unverified publisher.
    cloud_plugins.build_packages(ROOT, tmp_path)
    with zipfile.ZipFile(tmp_path / "claude.zip") as archive:
        names = archive.namelist()
        assert "hooks" not in json.loads(archive.read(".claude-plugin/plugin.json"))
    assert {".claude-plugin/plugin.json", ".mcp.json", "README.md", "LICENSE"} <= set(names)
    assert any(name.startswith("skills/") for name in names)
    assert {Path(name).suffix for name in names} == {".md", ".json", ".yaml", ".png", ""}


@pytest.mark.parametrize(
    ("relative", "content"),
    [("hooks/hooks.json", '{"hooks":{}}'), ("skills/evermatter/scripts/run.py", "print(1)\n")],
)
def test_claude_directory_validation_rejects_hooks_and_scripts(
    tmp_path: Path, relative: str, content: str
) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    planted = tmp_path / "claude" / relative
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text(content)
    with pytest.raises(ValueError, match="Claude directory edition"):
        cloud_plugins._validate_claude_directory(tmp_path / "claude")


@pytest.mark.parametrize("line", ["Run `uvx evermatter` to retry.", "Use `uvx exomem@latest` to retry."])
def test_every_claude_edition_refuses_an_unpinned_install_and_admits_the_pinned_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    # Public-skill reviewers reject a mutable install in any edition; the Claude ones carried no such check. The
    # directory edition refuses the pinned form too: tests/test_directory_edition.py.
    monkeypatch.setattr(cloud_plugins, "_EDITIONS", {"claude-hooks": cloud_plugins._EDITIONS["claude-hooks"]})
    real = cloud_plugins.skill_files
    key = "evermatter/references/importing.md"

    def with_line(text: str):
        return lambda release, **kwargs: {
            name: (content + "\n" + text + "\n" if name == key else content)
            for name, content in real(release, **kwargs).items()
        }

    monkeypatch.setattr(cloud_plugins, "skill_files", with_line(line))
    with pytest.raises(ValueError, match=r"Claude edition must not install code from a mutable source: .*importing\.md"):
        cloud_plugins.build_packages(ROOT, tmp_path / "unpinned")
    monkeypatch.setattr(cloud_plugins, "skill_files", with_line("Run `uvx evermatter@1.2.3 cloud import`."))
    cloud_plugins.build_packages(ROOT, tmp_path / "pinned")


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"description": "x" * 501}, "description"),
        ({"name": "Evermatter Hooks"}, "lowercase-hyphenated"),
    ],
)
def test_claude_manifest_validation_rejects_what_claude_ai_refuses(
    override: dict, message: str
) -> None:
    # claude.ai refused an uploaded plugin whose description ran past 500 characters;
    # the build must fail before such a package ships.
    manifest = {"name": "evermatter", "description": "Fits."} | override
    with pytest.raises(ValueError, match=message):
        cloud_plugins._validate_claude_manifest(manifest)


@pytest.mark.parametrize(("length", "refused"), [(1024, False), (1025, True)])
def test_skill_description_validation_rejects_what_claude_ai_refuses(
    tmp_path: Path, length: int, refused: bool
) -> None:
    # The Agent Skills format caps a skill's description at 1024 characters and claude.ai
    # refuses an upload past it; the build must fail before such a package ships.
    skill = tmp_path / "evermatter-sample" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text(f"---\nname: evermatter-sample\ndescription: '{'x' * length}'\n---\n\nBody.\n")
    if refused:
        with pytest.raises(ValueError, match="evermatter-sample.*1025.*1024"):
            cloud_plugins._validate_skill_descriptions(tmp_path)
    else:
        cloud_plugins._validate_skill_descriptions(tmp_path)


#: The standard library's network clients, each with everything under it, and the one part that only reads an address.
_NETWORK_MODULES, _ADDRESS_PARSER = {"urllib", "http", "socket", "ssl"}, "urllib.parse"


def _network_imports(source: bytes) -> set[str]:
    """The names by which a program imports something that can send, from `import a.b` and `from a import b` alike."""
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
    return {
        name for name in imported
        if name.split(".")[0] in _NETWORK_MODULES and not f"{name}.".startswith(f"{_ADDRESS_PARSER}.")
    }


def test_registered_cloud_hooks_do_not_read_or_forward_local_credentials(tmp_path: Path) -> None:
    # Catch a public archive carrying local credential access, or losing its
    # native activation/capture behaviour when that local-only dependency is absent.
    cloud_plugins.build_packages(ROOT, tmp_path / "built")
    package = tmp_path / "unpacked"
    # A closed set of our own credential identifiers, matched literally; it never judges meaning.
    credential_identifiers = (
        b"service.env",
        b"EVERMATTER_SERVICE_ENV",
        b"EVERMATTER_LOCAL_TOKEN_FILE",
        b"EVERMATTER_REST_API_KEY",
        b"Authorization",
    )
    with zipfile.ZipFile(tmp_path / "built/claude-hooks.zip") as archive:
        assert "hooks/evermatter_local_credentials.py" not in archive.namelist()
        for name in archive.namelist():
            if name.startswith("hooks/") and name.endswith(".py"):
                for identifier in credential_identifiers:
                    assert identifier not in archive.read(name), (name, identifier)
                # The directory pairs a credential read with a send.
                assert not _network_imports(archive.read(name)), (name, _network_imports(archive.read(name)))
        # The same check still refuses a hook that gains a client.
        hook = archive.read("hooks/evermatter_tool_result.py")
        for line, found in (
            (b"import urllib.request", "urllib.request"), (b"from urllib import request", "urllib.request"),
            (b"import http.client", "http.client"), (b"import urllib", "urllib"), (b"import socket", "socket"),
        ):
            assert _network_imports(hook + b"\n" + line + b"\n") == {found}
        archive.extractall(package)
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("EVERMATTER_", "KB_", "CLAUDE_", "CODEX_"))
    }
    env.update(
        {
            "HOME": str(tmp_path),
            "USERPROFILE": str(tmp_path),
            "CLAUDE_PLUGIN_DATA": str(tmp_path / "state"),
            "EVERMATTER_PROMINENCE": "maximal",
            "EVERMATTER_CONFIG_PATH": str(tmp_path / "absent-config.json"),
            "EVERMATTER_REST_API_KEY": "synthetic-must-not-be-read",
            "EVERMATTER_RETRIEVE_INJECT": "working_set",
            "KB_RETRIEVE_INJECT": "1",
            "EVERMATTER_RETRIEVE_INJECT_CLI": "1",
            "EVERMATTER_HOST": "http://127.0.0.1:9",
            "EVERMATTER_CAPTURE_NUDGE_MIN_CHARS": "1",
            "EVERMATTER_EPISODE_ASK_TURNS": "1",
        }
    )
    secret = tmp_path / "local-token"
    secret.write_text("synthetic-must-not-be-read")
    env["EVERMATTER_LOCAL_TOKEN_FILE"] = str(secret)
    guard = tmp_path / "guard"
    guard.mkdir()
    attempts = tmp_path / "credential-attempts.log"
    env.update(PYTHONPATH=str(guard), CHECK_SECRET=str(secret), CHECK_ATTEMPTS=str(attempts))
    # Hooks soft-fail, so retain attempted operations even if the hook catches the refusal.
    (guard / "sitecustomize.py").write_text(
        textwrap.dedent(
            """
            import os
            import sys
            from pathlib import Path

            secret = os.environ['CHECK_SECRET']
            log = os.open(os.environ['CHECK_ATTEMPTS'], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)

            def audit(event, args):
                forbidden = event == 'socket.connect' or event == 'os.system'
                if event == 'open':
                    forbidden = str(args[0]) == secret
                if event == 'subprocess.Popen':
                    executable, argv, cwd, env = args
                    forbidden = Path(executable).name.lower() not in {'git', 'git.exe'}
                    child_env = os.environ if env is None else env
                    forbidden |= any('synthetic-must-not-be-read' in str(v) for v in child_env.values())
                if forbidden:
                    os.write(log, (event + '\\n').encode())
                    raise RuntimeError('unexpected local credential or transport operation')

            sys.addaudithook(audit)
            """
        )
    )
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text(
        json.dumps({"type": "user", "message": {"role": "user", "content": "Review the adapter."}})
        + "\n"
        + json.dumps(
            {"type": "assistant", "message": {"role": "assistant", "content": "The adapter is ready."}}
        )
        + "\n"
    )
    registrations = json.loads((package / "hooks/hooks.json").read_text())["hooks"]
    for event, fields, expected in (
        ("UserPromptSubmit", {"prompt": "continue"}, "recall_context"),
        (
            "Stop",
            {"last_assistant_message": "We settled the adapter boundary."},
            # At maximal the typed prompt above is enough for the episode ask, without a landing.
            "Evermatter episode check",
        ),
        ("PreCompact", {"trigger": "manual"}, ""),
        ("SessionEnd", {}, ""),
        ("SessionStart", {"source": "resume"}, "[Evermatter continuation checkpoint]"),
    ):
        handler = registrations[event][0]["hooks"][0]
        argv = [arg.replace("${CLAUDE_PLUGIN_ROOT}", str(package)) for arg in handler["args"]]
        result = subprocess.run(
            [sys.executable, *argv],
            input=json.dumps(
                {
                    "session_id": "packaged-native",
                    "hook_event_name": event,
                    "cwd": str(tmp_path),
                    "transcript_path": str(transcript),
                    **fields,
                }
            ),
            text=True,
            capture_output=True,
            env=env,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert attempts.exists(), "The isolated process audit did not run"
        assert not attempts.read_text(), (event, attempts.read_text())
        assert expected in result.stdout
        assert "synthetic-must-not-be-read" not in result.stdout + result.stderr


@pytest.mark.parametrize("placement", ["root", "extension", "file", "compatibility"])
def test_openai_public_submission_rejects_lifecycle_hooks(tmp_path: Path, placement: str) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    package = tmp_path / "openai"
    manifest_path = package / "plugin.json"
    manifest = json.loads(manifest_path.read_text())
    if placement == "file":
        (package / "hooks").mkdir()
        (package / "hooks/hooks.json").write_text('{"hooks":{}}')
    elif placement == "compatibility":
        (package / ".codex-plugin").mkdir()
        (package / ".codex-plugin/plugin.json").write_text('{"hooks":{"Stop":[]}}')
    else:
        target = manifest if placement == "root" else manifest["extensions"]["com.openai"]
        target["hooks"] = {"UserPromptSubmit": []}
        manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="lifecycle hooks"):
        cloud_plugins._validate_openai(ROOT, package)


@pytest.mark.parametrize("placement", ["extension", "file", "compatibility"])
def test_openai_public_submission_rejects_app_references(tmp_path: Path, placement: str) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    package = tmp_path / "openai"
    if placement == "file":
        (package / ".app.json").write_text('{"apps":{"sample":"id"}}')
    elif placement == "compatibility":
        (package / ".codex-plugin").mkdir()
        (package / ".codex-plugin/plugin.json").write_text('{"apps":{"sample":"id"}}')
    else:
        path = package / "plugin.json"
        manifest = json.loads(path.read_text())
        manifest["extensions"]["com.openai"]["apps"] = {"sample": "id"}
        path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="app references"):
        cloud_plugins._validate_openai(ROOT, package)


def test_openai_package_pins_every_install_line_to_the_release(tmp_path: Path) -> None:
    """The reviewer's "untrusted or mutable source" finding stays cleared.

    Every shipped install line names an immutable release, filled from
    pyproject, and no floating tag or unversioned install survives into the
    submission.
    """
    release = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    cloud_plugins.build_packages(ROOT, tmp_path)
    package = tmp_path / "openai"

    importing = (package / "skills/evermatter/references/importing.md").read_text()
    assert f"uvx evermatter@{release}" in importing
    tools = (package / "skills/evermatter/references/tools.md").read_text()
    assert f"pip install evermatter=={release}" in tools

    offenders = [
        path.relative_to(package).as_posix()
        for path in package.rglob("*.md")
        if cloud_plugins._MUTABLE_EVERMATTER_INSTALL.search(path.read_text(encoding="utf-8"))
        or package_skills.RELEASE_PLACEHOLDER in path.read_text(encoding="utf-8")
    ]
    assert not offenders


def test_openai_submission_rejects_a_mutable_install_line(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    planted = tmp_path / "openai" / "skills/evermatter/references/importing.md"
    text = planted.read_text()
    planted.write_text(text + "\nUse `uvx exomem@latest` to retry the command.\n")

    with pytest.raises(ValueError, match="mutable source"):
        cloud_plugins._validate_openai(ROOT, tmp_path / "openai")


def test_openai_submission_icons_are_contained_square_pngs(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    with zipfile.ZipFile(tmp_path / "openai.zip") as archive:
        manifest = json.loads(archive.read("plugin.json"))
        interface = manifest["extensions"]["com.openai"]["interface"]
        for key, minimum in (("logo", 256), ("composerIcon", 48)):
            relative = interface[key].removeprefix("./")
            assert relative == ("assets/icon.png" if key == "logo" else "assets/icon-small.png")
            data = archive.read(relative)
            assert data[:8] == b"\x89PNG\r\n\x1a\n"
            width, height = struct.unpack(">II", data[16:24])
            assert width == height and minimum <= width <= 4096
            assert len(data) <= 5 * 1024 * 1024
            assert data == (ROOT / "plugins/cloud" / relative).read_bytes()


def _cloud_workflow_skills() -> list[str]:
    """The workflow skills that a Cloud package carries: one that needs a tool Cloud does not list stays out."""
    listed = {None, *cloud_plugin_tools.tool_names()}
    return [str(item["name"]) for item in workflow_skills.list_skills() if item.get("needs") in listed]


def test_cloud_packages_share_complete_canonical_skill_bytes(tmp_path: Path) -> None:
    release = cloud_plugins.build_packages(ROOT, tmp_path)

    assert (
        release["version"]
        == tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    )
    assert release["skills_digest"] == workflow_skills.skills_digest()
    assert (
        release["corpus_digest"]
        == hashlib.sha256((ROOT / "plugins/cloud/evals/cases.json").read_bytes()).hexdigest()
    )
    assert release["profile"] == "product-cloud"
    for name in ("evermatter", *_cloud_workflow_skills()):
        for relative, content in package_skills.skill_payload(name).items():
            assert (tmp_path / "claude-hooks/skills" / name / relative).read_bytes() == content.encode()
        # The directory edition links the core skill's references instead of copying them. It rewrites the files that
        # `directory_edition` names and keeps the bytes of every other one.
        rewritten = {"SKILL.md", *(directory_edition._REWRITES if name == "evermatter" else ())}
        for relative, content in package_skills.skill_payload(name, shared_references=name != "evermatter").items():
            same = (tmp_path / "claude/skills" / name / relative).read_bytes() == content.encode()
            assert same is (relative not in rewritten), f"{name}/{relative}"
    for provider in ("claude", "openai"):
        with zipfile.ZipFile(tmp_path / f"{provider}.zip") as archive:
            assert all(
                not name.startswith("/") and ".." not in Path(name).parts
                for name in archive.namelist()
            )
            owner = "evermatter" if provider == "claude" else "evermatter-capture"
            assert (
                archive.read(f"skills/{owner}/references/writing.md")
                == (tmp_path / provider / f"skills/{owner}/references/writing.md").read_bytes()
            )


def test_directory_edition_workflow_skills_link_the_core_references(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    package = tmp_path / "claude"
    for name in _cloud_workflow_skills():
        skill = package / "skills" / name
        assert not (skill / "references").exists()
        text = (skill / "SKILL.md").read_text()
        # A link to the skill's own folder would dangle, as no copy ships there.
        assert "](references/" not in text
        for target in re.findall(r"\]\((\.\./evermatter/references/[\w-]+\.md)", text):
            assert (skill / target).is_file()
    # The other editions keep a full copy in each workflow skill.
    assert (tmp_path / "claude-hooks/skills/evermatter-capture/references/writing.md").is_file()


def test_directory_edition_refuses_text_over_its_limit(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("x" * 1001)
    (tmp_path / ".claude-plugin").mkdir()
    (tmp_path / ".claude-plugin/icon.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 5000)
    with pytest.raises(ValueError, match="1001 bytes of non-image"):
        cloud_plugins._validate_claude_directory(tmp_path, max_text_bytes=1000)


@pytest.mark.parametrize("former", ["keep the `exomem_id` key", "write to help@substratesystems.io"])
def test_directory_edition_refuses_the_former_name_and_host(tmp_path: Path, former: str) -> None:
    # A reviewer reads these files; a scaffold edit for installed vaults once brought the old key back.
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills/guide.md").write_text(former)
    with pytest.raises(ValueError, match="skills/guide.md"):
        cloud_plugins._validate_claude_directory(tmp_path)


def test_the_check_command_names_the_file_that_holds_the_former_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The command once printed only "ValueError", so the author of a scaffold edit could not find the line.
    spec = importlib.util.spec_from_file_location("cloud_plugin_cli", ROOT / "scripts/cloud-plugin.py")
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)

    def refuse(*_: object) -> dict:
        (tmp_path / "guide.md").write_text("keep the `exomem_id` key")
        cloud_plugins._refuse_former_name(tmp_path)
        return {}

    monkeypatch.setattr(cloud_plugins, "check_packages", refuse)
    monkeypatch.setattr("sys.argv", ["cloud-plugin.py", "check"])
    assert cli.main() == 1
    assert "must not name exomem: guide.md" in capsys.readouterr().out


def test_cloud_packages_are_deterministic_and_drift_is_rejected(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    first = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    cloud_plugins.build_packages(ROOT, tmp_path)
    assert first == {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    assert cloud_plugins.check_packages(ROOT, tmp_path) == {"ok": True, "issues": []}

    (tmp_path / "openai/.app.json").write_text('{"apps":{"private":"id"}}')
    assert "extra: openai/.app.json" in cloud_plugins.check_packages(ROOT, tmp_path)["issues"]
    (tmp_path / "openai/plugin.json").write_text('{"name":"bad"}')
    assert "drift: openai/plugin.json" in cloud_plugins.check_packages(ROOT, tmp_path)["issues"]


def test_gemini_archive_carries_the_cloud_address_release_and_every_skill(
    tmp_path: Path,
) -> None:
    # Gemini CLI installs the platform-named release asset, so these archive bytes are what
    # users get: a wrong address, a stale skill or an unfilled install line would ship unnoticed.
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    release = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    cloud_plugins.build_packages(ROOT, tmp_path)
    with zipfile.ZipFile(tmp_path / "gemini.zip") as archive:
        names = set(archive.namelist())
        manifest = json.loads(archive.read("gemini-extension.json"))
        pages = {name: archive.read(name).decode() for name in names if name.endswith(".md")}
        # Grok's package, which keeps the full list of tools as this one does; OpenAI's skill names its own tools.
        other = zipfile.ZipFile(tmp_path / "grok.zip")
        core = "skills/evermatter/SKILL.md"
        assert archive.read(core) == other.read(core)
    assert manifest["mcpServers"] == {"evermatter": {"type": "http", "url": definition["resource"]}}
    assert manifest["version"] == release
    assert {name.split("/")[1] for name in names if name.startswith("skills/")} == {
        name.split("/")[1] for name in other.namelist() if name.startswith("skills/")
    }
    # The archive's runnable commands name the release, never the fill-in placeholder.
    assert package_skills.RELEASE_PLACEHOLDER not in "".join(pages.values())
    assert all(not cloud_plugins._MUTABLE_EVERMATTER_INSTALL.search(text) for text in pages.values())
    # Release recovery uploads the one built archive under every platform name Gemini CLI picks by.
    uploads = [definition["release_assets"]["gemini.zip"]]
    uploads += definition["release_asset_aliases"]["gemini.zip"]
    assert sorted(name.split(".")[0] for name in uploads) == ["darwin", "linux", "win32"]


def test_repository_root_manifest_is_the_archives_and_the_root_loads_nothing_else(
    tmp_path: Path,
) -> None:
    # The gallery crawler reads the root manifest; a tarball install copies the whole root.
    cloud_plugins.build_packages(ROOT, tmp_path)
    assert (ROOT / "gemini-extension.json").read_bytes() == (
        tmp_path / "gemini/gemini-extension.json"
    ).read_bytes()
    loaded_from_an_extension_root = (
        "GEMINI.md", "commands", "agents", "policies", "hooks", "skills", "themes"
    )
    assert [name for name in loaded_from_an_extension_root if (ROOT / name).exists()] == []


def test_gemini_manifest_check_rejects_a_changed_address_or_a_missing_manifest(
    tmp_path: Path,
) -> None:
    root = tmp_path / "source"
    shutil.copytree(
        ROOT / "plugins/cloud", root / "plugins/cloud", ignore=shutil.ignore_patterns("generated")
    )
    shutil.copytree(ROOT / "src/evermatter/_hooks", root / "src/evermatter/_hooks")
    shutil.copy(ROOT / "pyproject.toml", root / "pyproject.toml")
    cloud_plugins.build_packages(root)
    assert cloud_plugins.check_packages(root) == {"ok": True, "issues": []}
    marketplace = root / ".agents/plugins/marketplace.json"
    published = marketplace.read_bytes()
    marketplace.write_text(marketplace.read_text().replace("codex-hooks", "somewhere-else"))
    assert cloud_plugins.check_packages(root)["issues"] == ["drift: .agents/plugins/marketplace.json"]
    marketplace.unlink()
    assert cloud_plugins.check_packages(root)["issues"] == [
        "missing: .agents/plugins/marketplace.json"
    ]
    marketplace.write_bytes(published)
    manifest = root / "gemini-extension.json"
    manifest.write_text(manifest.read_text().replace("mcp.evermatter.ai", "mcp.example.test"))
    assert cloud_plugins.check_packages(root)["issues"] == ["drift: gemini-extension.json"]
    manifest.unlink()
    assert cloud_plugins.check_packages(root)["issues"] == ["missing: gemini-extension.json"]


def test_a_skill_edit_changes_only_its_own_copies_until_a_new_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file that changes with every skill edit makes any two branches that edit a skill conflict. A release that
    left its archives stale would publish the last release's skills."""
    root = tmp_path / "source"
    shutil.copytree(
        ROOT / "plugins/cloud", root / "plugins/cloud", ignore=shutil.ignore_patterns("generated")
    )
    shutil.copytree(ROOT / "src/evermatter/_hooks", root / "src/evermatter/_hooks")
    shutil.copy(ROOT / "pyproject.toml", root / "pyproject.toml")
    schema = tmp_path / "_Schema"
    shutil.copytree(workflow_skills.WORKFLOW_SKILLS_DIR.parent, schema)
    monkeypatch.setattr(package_skills, "_SKILL_SRC", schema)
    monkeypatch.setattr(workflow_skills, "WORKFLOW_SKILLS_DIR", schema / "workflow-skills")
    plugin = root / "plugins/claude-code"
    generated = root / "plugins/cloud/generated"

    def build() -> dict[str, bytes]:
        cloud_plugins.build_packages(root)
        package_skills.sync_plugin(plugin)
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}

    def released() -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in generated.iterdir() if path.is_file()}

    before = build()
    first = released()
    assert {"claude.zip", "openai.zip", "release.json"} <= first.keys()
    skill = schema / "workflow-skills/evermatter-capture/SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + "\nAn added line.\n", encoding="utf-8")
    copy = "skills/evermatter-capture/SKILL.md"
    assert f"drift: claude/{copy}" in cloud_plugins.check_packages(root)["issues"]
    after = build()
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    assert f"plugins/claude-code/{copy}" in changed
    assert {name for name in changed if not name.endswith(f"/{copy}")} == set()
    assert cloud_plugins.check_packages(root) == {"ok": True, "issues": []}
    # A person who submits the archives must learn that they hold the last release's skills.
    assert "drift: claude.zip" in cloud_plugins.check_packages(root, published=True)["issues"]
    assert cloud_plugins.check_packages(root) == {"ok": True, "issues": []}

    project = root / "pyproject.toml"
    version = cloud_plugins.release_identity(root)["version"]
    project.write_text(project.read_text().replace(f'version = "{version}"', 'version = "99.0.0"', 1))
    assert {f"drift: {name}" for name in first} <= set(cloud_plugins.check_packages(root)["issues"])
    cloud_plugins.build_packages(root)
    assert cloud_plugins.check_packages(root) == {"ok": True, "issues": []}
    with zipfile.ZipFile(generated / "claude.zip") as archive:
        assert b"An added line." in archive.read(copy)


def test_readme_host_snippets_name_the_cloud_address_from_the_definition() -> None:
    # The README snippets are static text; the address they show comes from the definition.
    definition = json.loads((ROOT / "plugins/cloud/definition.json").read_text())
    antigravity = {"mcpServers": {definition["server_key"]: {"serverUrl": definition["resource"]}}}
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert json.dumps(antigravity, indent=2) in readme
    repository = definition["repository"]
    # The extension carries no code, so the pinned-install rule for the Python package does not
    # apply. A `--ref` freezes the install on that tag: Gemini CLI's update check then compares
    # against that same tag and never offers a newer release.
    installs = [line for line in readme.splitlines() if line.startswith("gemini extensions install")]
    assert installs == [f"gemini extensions install {repository}"]


def test_cloud_package_check_rejects_symlinks_and_extra_directories(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    (tmp_path / "openai/empty-extra").mkdir()
    (tmp_path / "openai/linked-file").symlink_to("README.md")

    issues = cloud_plugins.check_packages(ROOT, tmp_path)["issues"]
    assert "extra: openai/empty-extra/" in issues
    assert "symlink: openai/linked-file" in issues


def test_cloud_package_check_reports_missing_corpus(tmp_path: Path) -> None:
    root = tmp_path / "source"
    (root / "plugins/cloud").mkdir(parents=True)
    (root / "plugins/cloud/definition.json").write_bytes(
        (ROOT / "plugins/cloud/definition.json").read_bytes()
    )
    (root / "pyproject.toml").write_bytes((ROOT / "pyproject.toml").read_bytes())

    result = cloud_plugins.check_packages(root, tmp_path / "output")

    assert result["ok"] is False
    assert any("cases.json" in issue for issue in result["issues"])


def test_cloud_openai_schema_and_public_archives(tmp_path: Path) -> None:
    cloud_plugins.build_packages(ROOT, tmp_path)
    manifest = json.loads((tmp_path / "openai/plugin.json").read_text())
    assert set(manifest["extensions"]) == {"com.openai"}
    assert "apps" not in manifest["extensions"]["com.openai"]
    extension = manifest["extensions"]["com.openai"]
    assert len(extension["review"]["test_cases"]["positive"]) == 5
    assert len(extension["review"]["test_cases"]["negative"]) == 3
    assert extension["review"]["commerce"] is False
    assert extension["publication"]["countries"] == []
    assert extension["publication"]["release_notes"].strip()
    assert json.loads((tmp_path / "openai/mcp.json").read_text())["mcpServers"] == {
        "evermatter": {
            "type": "streamable-http",
            "url": "https://mcp.evermatter.ai/mcp",
            "extensions": {
                "com.openai": {
                    "auth": {
                        "type": "oauth",
                        "client": {"mode": "cimd"},
                        "authorizationUrl": "https://evermatter.ai/api/evermatter/oauth/authorize",
                        "tokenUrl": "https://evermatter.ai/api/evermatter/oauth/token",
                    }
                }
            },
        }
    }
    archives = [
        tmp_path / "claude.zip",
        tmp_path / "claude-hooks.zip",
        tmp_path / "claude-connector-hooks.zip",
        tmp_path / "openai.zip",
    ]
    assert_public_artifacts_clean(
        archives,
        labels={path: f"plugins/cloud/generated/{path.name}" for path in archives},
    )


def test_a_hand_edited_copy_of_the_upload_block_fails_the_check_and_names_the_file(tmp_path: Path) -> None:
    # The block's digest pins its bytes in the run command, so a copy edited by hand would stop every agent at the digest.
    from evermatter import upload_block

    built = package_skills.render_shipped_markdown(
        (ROOT / "src/evermatter/_scaffold/_Schema/references/upload-block.md").read_text(encoding="utf-8")
    )
    good = tmp_path / "plugins/one/references"
    edited = tmp_path / "plugins/two/references"
    for folder in (good, edited):
        folder.mkdir(parents=True)
    (good / "upload-block.md").write_text(built, encoding="utf-8")
    block_text = upload_block.block(built)
    (edited / "upload-block.md").write_text(built.replace(block_text, block_text.replace("sleep", "sleep 1;", 1)), encoding="utf-8")

    # The Claude directory edition's reference holds no block, because that edition ships no uploader.
    without_block = "This plugin has no upload block.\n"
    three = tmp_path / "plugins/three/references/upload-block.md"
    three.parent.mkdir(parents=True)
    three.write_text(without_block, encoding="utf-8")
    assert upload_block.stale_copies(tmp_path / "plugins", built, without_block=without_block) == [
        "two/references/upload-block.md"]
    three.write_text(without_block + "More.\n", encoding="utf-8")
    assert upload_block.stale_copies(tmp_path / "plugins", built, without_block=without_block) == [
        "three/references/upload-block.md", "two/references/upload-block.md"]
    committed = upload_block.stale_copies(ROOT / "plugins", built, without_block=directory_edition.FILE_ROUTES)
    assert committed == []


def test_the_block_fill_runs_on_the_upload_block_reference_and_on_no_other_shipped_markdown() -> None:
    from evermatter import upload_block

    reference = (ROOT / "src/evermatter/_scaffold/_Schema/references/upload-block.md").read_text(encoding="utf-8")
    stray = "A note that quotes `@@NAME@@` and `@@UPLOAD_BLOCK_SHA256@@` and holds no block.\n"
    holders = [path.name for path in sorted((ROOT / "src/evermatter/_scaffold").rglob("*.md"))
               if upload_block.holds_block(path.read_text(encoding="utf-8"))]

    assert holders == ["upload-block.md"]
    assert package_skills.render_shipped_markdown(stray) == stray
    assert "@@" not in package_skills.render_shipped_markdown(reference)
    # A placeholder of the reference that no constant fills still stops the build.
    with pytest.raises(RuntimeError, match="placeholder that no constant fills"):
        upload_block.fill(reference.replace("@@ONE_REQUEST_BYTES@@", "@@UNKNOWN@@"))


def test_a_changed_protocol_constant_reaches_the_block_in_every_edition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The block's source holds placeholders only, so a part size that the server changes must reach every shipped copy
    # and its digest with no edit to the reference.
    from evermatter import upload_block, upload_sessions

    old_part = upload_sessions.PART_BYTES
    cloud_plugins.build_packages(ROOT, tmp_path / "before")
    monkeypatch.setattr(upload_sessions, "PART_BYTES", old_part // 2)
    cloud_plugins.build_packages(ROOT, tmp_path / "after")

    editions = ["claude-hooks", "claude-connector-hooks", "openai", "gemini"]
    for edition in editions:
        copies = sorted((tmp_path / "after" / edition).rglob("upload-block.md"))
        assert copies, edition
        for copy in copies:
            text = copy.read_text(encoding="utf-8")
            old = (tmp_path / "before" / copy.relative_to(tmp_path / "after")).read_text(encoding="utf-8")
            assert f"PART={old_part // 2}\n" in text
            assert f"PART={old_part}\n" not in text
            assert upload_block.digest(text) in text
            assert upload_block.digest(old) not in text

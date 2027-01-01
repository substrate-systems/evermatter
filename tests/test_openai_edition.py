"""The packages that ChatGPT and Codex install name only the tools of the list that Evermatter Cloud gives those apps."""

from __future__ import annotations

import importlib.util
import re
import shutil
from pathlib import Path
from types import ModuleType

import pytest

from evermatter import cloud_plugins, openai_edition, public_surface
from evermatter.capabilities import OPENAI_LIST

ROOT = Path(__file__).resolve().parents[1]
EDITIONS = ("openai", "codex-hooks")


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("editions")
    cloud_plugins.build_packages(ROOT, output)
    return output


def _hook(built: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"built_{name}", built / "codex-hooks/hooks" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("edition", EDITIONS)
def test_no_text_of_a_package_names_a_general_tool_or_an_operation_of_one(built: Path, edition: str) -> None:
    # An app with this list cannot call them, so a skill that names one sends the agent into a refusal.
    operations = {name for door in public_surface.public_surface().doors.values() for name in door}
    listed = set(public_surface.public_surface(OPENAI_LIST).tools) | set(public_surface.PASSTHROUGH_COMMANDS.values())
    unlisted = set(public_surface.public_surface().tools) - listed
    texts = list((built / edition).rglob("*.md"))
    assert len(texts) > 20
    for path in texts:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\b(inspect|manage)_memory\b", text), path
        assert not {name for name in operations if f"`{name}`" in text or f'"{name}"' in text}, path
        assert not {name for name in unlisted if re.search(rf"\b{name}\b", text)}, path


@pytest.mark.parametrize("edition", EDITIONS)
def test_no_text_of_a_package_says_how_to_keep_a_secret(built: Path, edition: str) -> None:
    # OpenAI forbids it, and the list has no such option. The full text of the skill explains it.
    told = [path for path in (built / edition).rglob("*.md") if "keep_secret" in path.read_text(encoding="utf-8")]
    assert not told
    assert "keep_secret" in (built / "claude-hooks/skills/evermatter/references/page-types.md").read_text(encoding="utf-8")


def test_the_other_packages_keep_the_general_tools(built: Path) -> None:
    text = (built / "claude-hooks/skills/evermatter/references/tools.md").read_text(encoding="utf-8")
    assert "manage_memory(" in text and "inspect_memory(" in text


@pytest.mark.parametrize(("added", "named"), [
    ('Call `manage_memory(operation="files.move", arguments={...})`.', "manage_memory"),
    ("Look with `maintenance.audit` first.", "maintenance.audit"),
    ("Call `search_public_transcripts(query=...)`.", "search_public_transcripts"),
    ('Call `move_page(old_path="a")`.', "old_path"),
    ('Call `show_history(of="week")`.', "week"),
    ("See [the plan](references/no-such-file.md).", "no-such-file.md"),
])
def test_the_build_refuses_a_text_that_the_list_cannot_serve_and_names_the_file(
    built: Path, tmp_path: Path, added: str, named: str
) -> None:
    package = tmp_path / "package"
    shutil.copytree(built / "openai", package)
    openai_edition.refuse_unlisted(package)
    skill = package / "skills/evermatter-merge/SKILL.md"
    skill.write_text(skill.read_text(encoding="utf-8") + f"\n{added}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=re.escape(named)) as refused:
        openai_edition.refuse_unlisted(package)
    assert "skills/evermatter-merge/SKILL.md" in str(refused.value)


def test_a_passage_that_the_scaffold_lost_stops_the_build() -> None:
    with pytest.raises(ValueError, match="recall.md"):
        openai_edition._shaped("recall.md", "# Recall\n\nNothing that this edition rewrites.\n")


def test_a_call_of_a_general_tool_becomes_the_call_of_its_typed_tool() -> None:
    spelled = openai_edition.spell_calls(
        'Run `inspect_memory(operation="review.evolution", arguments={"query": "<subject>"})`, then `files.trash`.'
    )
    assert spelled == 'Run `show_history(of="subject", subject="<subject>")`, then `list_pages`.'
    with pytest.raises(ValueError, match="maintenance.audit"):
        openai_edition.spell_calls('Run `inspect_memory(operation="maintenance.audit")`.', "tools.md")


@pytest.mark.parametrize("tool", ["create_entity", "add_records", "create_plan", "change_collection", "move_page", "create_note"])
def test_the_capture_hook_of_the_codex_package_counts_a_save_with_a_tool_of_the_list(built: Path, tool: str) -> None:
    capture = _hook(built, "evermatter_capture_nudge")
    assert capture._successful_kb_write({"name": f"mcp__evermatter__{tool}", "input": {"name": "Dr. Lee"}})


def test_the_capture_hook_still_counts_a_save_through_a_personal_server_and_no_read(built: Path) -> None:
    capture = _hook(built, "evermatter_capture_nudge")
    door = {"operation": "connections.create_entity", "arguments": {"name": "Dr. Lee"}}
    assert capture._successful_kb_write({"name": "mcp__evermatter__manage_memory", "input": door})
    assert not capture._successful_kb_write({"name": "mcp__evermatter__find_entity", "input": {"name": "Dr. Lee"}})


def test_the_hooks_of_the_codex_package_ask_for_no_step_that_the_list_lacks(built: Path) -> None:
    capture, retrieve = _hook(built, "evermatter_capture_nudge"), _hook(built, "evermatter_retrieve_nudge")
    state = {"workflow_episode": "ep-" + "0" * 32, "coverage_next": "unknown", "last_coverage_check_ts": 0.0}
    assert capture._coverage_ask(state, 10_000.0, 0) is None
    (line,) = retrieve._upkeep_lines({"upkeep": {"items": [
        {"id": "ab12", "why": "It is due", "subject": {"title": "Sample page"}, "context_route": {"args": {"ref": "r1"}}}]}})
    assert "read_review_item" in line and "inspect_memory" not in line

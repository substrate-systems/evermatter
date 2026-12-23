"""The `write-time-identity-candidates` doctrine, in the carriers that do not
share the compact-bootstrap byte ceiling: the shipped skill scaffold, the
`remember`/`replace_memory`/`create_note`/`add_observation` schema guidance, and the capture texts
that today forbid the exact first-mention case this change asks for.

`tests/test_bootstrap_activation_carrier.py` and `tests/test_prominence*.py`
own the fourth carrier -- the compact bootstrap contract at `balanced` and
`maximal` -- which IS byte-budgeted and is tracked separately.
"""

from __future__ import annotations

import pathlib

import pytest
from test_mcp_schema_fidelity import _build_server, _live_schemas

import evermatter
from evermatter import commands, semantic_authoring

REPO_ROOT = pathlib.Path(evermatter.__file__).parents[2]
SRC_ROOT = pathlib.Path(evermatter.__file__).parent

SCAFFOLD_SKILL = SRC_ROOT / "_scaffold" / "_Schema" / "SKILL.md"
PLUGIN_SKILL = REPO_ROOT / "plugins" / "claude-code" / "skills" / "evermatter" / "SKILL.md"

CAPTURE_SKILL_SOURCE = (
    SRC_ROOT / "_scaffold" / "_Schema" / "workflow-skills" / "evermatter-capture" / "SKILL.md"
)
CAPTURE_SKILL_PLUGIN = (
    REPO_ROOT / "plugins" / "claude-code" / "skills" / "evermatter-capture" / "SKILL.md"
)

WRITING_SOURCE = SRC_ROOT / "_scaffold" / "_Schema" / "references" / "writing.md"
WRITING_PLUGIN = (
    REPO_ROOT / "plugins" / "claude-code" / "skills" / "evermatter" / "references" / "writing.md"
)

# The Stop-hook capture check is not a carrier: it names the incident rules and points
# here (`tests/test_nudge_diet.py`), so the doctrine lives in exactly these texts.

#: The phrases that forbade the first-mention case, or limited an `undeclared_referents` creation to a
#: recurring name (`mutation-results.md`, before `teach-linking-on-public-writes`).
OLD_PHRASES = ("stable recurring identity", "stable, recurring, central", "stable, recurring and useful")


def _command(name: str):
    return next(command for command in commands.PRODUCT_COMMANDS if command.name == name)


def _param(command, name: str):
    return next(param for param in command.params if param.name == name)


# --------------------------------------------------------------------- 3.2, scaffold


def _before_writing_section(text: str) -> str:
    lines = text.splitlines()
    start = lines.index("## Before writing")
    for offset, line in enumerate(lines[start + 1 :], start=start + 1):
        if line.startswith("## "):
            return "\n".join(lines[start + 1 : offset])
    return "\n".join(lines[start + 1 :])


@pytest.mark.parametrize("skill", [SCAFFOLD_SKILL, PLUGIN_SKILL])
def test_the_scaffold_teaches_linking_named_identities(skill: pathlib.Path) -> None:
    # The section moved out of SKILL.md into a reference (`shrink-bootstrap`); the
    # skill keeps a pointer to it.
    assert "references/before-writing.md" in skill.read_text(encoding="utf-8")
    section = (skill.parent / "references" / "before-writing.md").read_text(encoding="utf-8")

    assert "Wikilink" in section
    assert "whether or not a page exists yet" in section
    assert "entity_candidate" in section
    assert "in the same turn" in section


# ------------------------------------------------------------- 3.3, the write surface


def test_remember_and_replace_memory_content_teaches_linking() -> None:
    for name in ("remember", "replace_memory"):
        content_help = _param(_command(name), "content").help

        assert semantic_authoring.LINK_NAMED_IDENTITIES_GUIDANCE in content_help


def test_the_listed_create_note_and_add_observation_schemas_teach_linking(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hookless client reads only the listed schemas: both write tools carry the one sentence."""
    listed = _live_schemas(_build_server(monkeypatch, tmp_path))

    for tool, field in (("create_note", "content"), ("add_observation", "text")):
        described = listed[tool]["inputSchema"]["properties"][field]["description"]
        assert semantic_authoring.LINK_NAMED_IDENTITIES_GUIDANCE in described, tool


# ------------------------------------------------------------------- 3.4, capture texts


def _rendered_prose(path: pathlib.Path) -> str:
    """A Markdown file's own text with hard line wraps collapsed."""
    return " ".join(path.read_text(encoding="utf-8").split())


@pytest.mark.parametrize(
    "path",
    [
        CAPTURE_SKILL_SOURCE,
        CAPTURE_SKILL_PLUGIN,
        WRITING_SOURCE,
        WRITING_PLUGIN,
    ],
)
def test_each_capture_text_now_permits_a_first_mention_entity(path: pathlib.Path) -> None:
    prose = _rendered_prose(path)

    assert "stable, and central or recurring" in prose
    for phrase in OLD_PHRASES:
        assert phrase not in prose


def test_no_shipped_source_or_plugin_file_still_says_recurrence_is_required() -> None:
    """Repository-wide grep for the forbidden phrases (task 3.4), scoped to
    the shipped tree rather than the OpenSpec change that documents the
    rewording historically."""
    offenders: list[str] = []
    for root in (SRC_ROOT, REPO_ROOT / "plugins"):
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".md"}:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for phrase in OLD_PHRASES:
                if phrase in text:
                    offenders.append(f"{path}: {phrase!r}")

    assert offenders == []


def test_the_engagement_reference_keeps_a_helpers_report_and_exempts_only_git_and_the_users_own_files() -> None:
    """A client without the Stop hook learns the rule for a helper's report only from this passage."""
    reference = (SCAFFOLD_SKILL.parent / "references" / "engagement.md").read_text(encoding="utf-8")
    adoption = " ".join(reference.split("## Generated artifact adoption", 1)[1].split("\n1. ", 1)[0].split())

    assert "report that a helper or a workflow run hands to you" in adoption
    assert "inside a git working tree" in adoption and "the user's own files that you edit" in adoption
    assert "Files you write in the user's own workspace" not in adoption

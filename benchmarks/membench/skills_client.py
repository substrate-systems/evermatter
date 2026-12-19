"""The skills-only client staging that the session-close engine and the incident runner share.

A skills-only client stands in for claude.ai: no hooks, the MCP tools deferred behind a tool
search, the server instructions not shown, and skills installed as files that the agent sees by
description until it loads one. ``deferred-skill`` installs the arm's core skill alone, as an
uploaded skill; ``plugin-skills`` installs every skill the arm's Claude Code plugin ships, as a
marketplace install provides them. In both modes the server serves the claude.ai surface over
either transport.

The instructionless launcher starts the arm's own ``python -m evermatter`` entry point with the
initialize instructions removed. claude.ai shows a third-party server's instructions to the
model only after a tool loads (operator check, 2026-11-24), so a skills-only client must not
send them. It relies on ``build_server`` reading the module global at call time, which holds
for the stdio and the HTTP transport alike.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from evermatter import workflow_skills

SKILL_CLIENT_MODES = ("deferred-skill", "plugin-skills")
SKILL_CLIENT_TOOLS = "ToolSearch,Skill"
#: The built-in tools each skills-only mode allows; the modes differ in staged skills, not tools.
CLIENT_TOOLS = {mode: SKILL_CLIENT_TOOLS for mode in SKILL_CLIENT_MODES}
#: The surface the arm's server serves a skills-only client: these clients stand in for claude.ai.
SURFACE = "claude-ai"
INSTRUCTIONLESS_SERVER = (
    "import runpy, sys; import evermatter.server as server; server.SERVER_INSTRUCTIONS = None; "
    "sys.argv = ['exomem', *sys.argv[1:]]; runpy.run_module('evermatter', run_name='__main__', alter_sys=True)"
)


def server_args() -> list[str]:
    """The argv prefix that starts the arm's server through the instructionless launcher."""
    return ["-c", INSTRUCTIONLESS_SERVER]


def core_skill(arm_root: Path) -> Path:
    """The core skill as the arm's users have it. Its source lacks the release that packaging writes into it, so a
    session that presents the source's value gets another reply from the server than a user's session does."""
    return Path(arm_root) / "plugins" / "claude-code" / "skills" / workflow_skills.CORE_SKILL_NAME


def stage_skills(mode: str, arm_root: Path, cwd: Path) -> Path:
    """Install the mode's skills under ``<cwd>/.claude/skills``; return the core skill's SKILL.md.

    ``deferred-skill`` installs the shipped scaffold as one project skill minus its
    ``project-keys.yaml`` (a private-vault overlay the public skill does not carry).
    ``plugin-skills`` replaces the folder with the plugin's skills, one directory each.
    """
    skills = cwd / ".claude" / "skills"
    if mode == "deferred-skill":
        target = skills / workflow_skills.CORE_SKILL_NAME
        shutil.rmtree(target, ignore_errors=True)
        shutil.copytree(core_skill(arm_root), target, ignore=shutil.ignore_patterns("project-keys.yaml"))
        return target / "SKILL.md"
    shutil.rmtree(skills, ignore_errors=True)
    shutil.copytree(arm_root / "plugins" / "claude-code" / "skills", skills)
    return skills / workflow_skills.CORE_SKILL_NAME / "SKILL.md"


def settings() -> dict:
    """The client settings of a skills-only session: hooks off and the tool search on."""
    return {"disableAllHooks": True, "env": {"ENABLE_TOOL_SEARCH": "true"}}


def settings_file(work: Path) -> Path:
    """The settings file of a skills-only session under ``work``."""
    path = work / "settings.json"
    path.write_text(json.dumps(settings()), encoding="utf-8")
    return path


def start_problem(init: dict) -> str | None:
    """Why a skills-only start is unproven: the core skill or the tool search was not offered.

    ``init`` is the session's init event (or a mapping with ``init_skills`` and ``init_tools``).
    """
    skills = init.get("skills", init.get("init_skills")) or ()
    tools = init.get("tools", init.get("init_tools")) or ()
    if workflow_skills.CORE_SKILL_NAME not in skills or "ToolSearch" not in tools:
        return (
            "a skills-only start did not list the core skill or the tool search; "
            "the chat-app stand-in is unproven"
        )
    return None

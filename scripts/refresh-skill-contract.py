#!/usr/bin/env python
"""Refresh the shared portable rules and authoring projections."""

from __future__ import annotations

import argparse
import inspect
import pprint
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from evermatter import (  # noqa: E402
    activation_conventions,
    domain_profiles,
    domain_registers,
    read_next_action,
    repository_identity,
    semantic_authoring,
    vault_skills,
    workflow_skills,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="verify the maintained projections"
    )
    args = parser.parse_args()
    concise = semantic_authoring.render_concise()
    schema = workflow_skills.WORKFLOW_SKILLS_DIR.parent
    targets = [schema / "references" / "semantic-authoring.md"]
    changes = {}
    for target in targets:
        text = target.read_text(encoding="utf-8")
        start = text.index("<!-- evermatter-semantic-authoring:")
        changes[target] = text[:start] + concise
    doc = REPO_ROOT / "docs" / "semantic-language.md"
    text = doc.read_text(encoding="utf-8")
    start = "<!-- BEGIN GENERATED SEMANTIC AUTHORING CONTRACT -->\n"
    end = "<!-- END GENERATED SEMANTIC AUTHORING CONTRACT -->"
    before, block = text.split(start, 1)
    _, after = block.split(end, 1)
    changes[doc] = before + start + concise + end + after
    hook = REPO_ROOT / "src/evermatter/_hooks/evermatter_retrieve_nudge.py"
    text = hook.read_text(encoding="utf-8")
    start = "# BEGIN GENERATED RECALL COMPATIBILITY\n"
    end = "# END GENERATED RECALL COMPATIBILITY"
    before, rest = text.split(start, 1)
    _, after = rest.split(end, 1)
    moves = read_next_action.templates("`recall_context`", "`read_page`", "`search_memory`")
    # The hook runs without the installed package. Embed the same task-lead renderer.
    lead_label = inspect.getsource(vault_skills.task_lead_label)
    compatibility = (
        f"_COMPAT_NEXT_ACTION = {pprint.pformat(moves, width=100)}\n"
        f"KIND_SKILL = {vault_skills.KIND_SKILL!r}\n\n\n{lead_label}"
    )
    hook_text = before + start + compatibility + end + after
    start = "# BEGIN GENERATED DOMAIN REGISTER DISPLAY\n"
    end = "# END GENERATED DOMAIN REGISTER DISPLAY"
    before, rest = hook_text.split(start, 1)
    _, after = rest.split(end, 1)
    _, register_limit = activation_conventions.BUDGET_BOUNDS["domain_registers_max_chars"]
    register_display = (
        f"_REGISTERS_MAX_CHARS = {register_limit}\n"
        f"_REGISTERS_HEADER = {domain_registers.DISPLAY_HEADER!r}\n"
        f"_REGISTERS_STALE_NOTICE = {domain_registers.STALE_NOTICE!r}\n\n\n"
        f"{inspect.getsource(domain_registers.register_line)}\n\n"
        f"DEFINITIONS_FRAME = {domain_profiles.DEFINITIONS_FRAME!r}\n"
        f"DEFINITIONS_SEPARATOR = {domain_profiles.DEFINITIONS_SEPARATOR!r}\n"
        f"REVIEW_DUE = {domain_profiles.REVIEW_DUE!r}\n\n\n"
        f"{inspect.getsource(domain_profiles.line_text)}\n\n"
        f"{inspect.getsource(domain_profiles.item_line)}\n\n"
        f"{inspect.getsource(domain_profiles.definition_text)}"
    )
    hook_text = before + start + register_display + end + after
    start = "# BEGIN GENERATED REPOSITORY KEY\n"
    end = "# END GENERATED REPOSITORY KEY"
    before, rest = hook_text.split(start, 1)
    _, after = rest.split(end, 1)
    # The hook derives the repository key without the installed package: embed the package's own functions.
    repository_key = (
        f"REPOSITORY_KEY_LABEL = {repository_identity.REPOSITORY_KEY_LABEL!r}\n"
        f"REPOSITORY_KEY_HEX = {repository_identity.REPOSITORY_KEY_HEX}\n"
        # Keeps its bytes: stored or signed data derives from the workspace key, so the rename never changes it.
        f"WORKSPACE_KEY_LABEL = {repository_identity.WORKSPACE_KEY_LABEL!r}\n"
        f"WORKSPACE_KEY_HEX = {repository_identity.WORKSPACE_KEY_HEX}\n"
        f"_GIT_CONFIG_MAX_BYTES = {repository_identity._GIT_CONFIG_MAX_BYTES}\n"  # noqa: SLF001
        # The hook caps the repositories it names with the cap the service enforces.
        f"MAX_TOUCHED_REPOSITORIES = {repository_identity.MAX_TOUCHED_REPOSITORIES}\n\n\n"
        + "\n\n".join(
            inspect.getsource(function)
            for function in (
                repository_identity.normalise_remote,
                repository_identity.repository_key,
                repository_identity.workspace_root,
                repository_identity.workspace_key,
                repository_identity._read_regular,  # noqa: SLF001
                repository_identity._git_config_path,  # noqa: SLF001
                repository_identity.origin_remote,
                repository_identity.repository_key_for,
            )
        )
    )
    changes[hook] = before + start + repository_key + end + after
    stale = [path for path, text in changes.items() if path.read_text(encoding="utf-8") != text]
    if args.check:
        if stale:
            raise SystemExit(
                "authoring projections are stale: "
                + ", ".join(str(p.relative_to(REPO_ROOT)) for p in stale)
            )
    else:
        for path in stale:
            path.write_text(changes[path], encoding="utf-8", newline="\n")
    for name, source in workflow_skills.contract_sources(schema):
        if name.startswith("workflow-skills/"):
            workflow_skills.validate_contract_projection(source.parent.name, source.parent)
    workflow_skills.validate_contract_projection(workflow_skills.CORE_SKILL_NAME, schema, core=True)
    print(f"{'checked' if args.check else 'refreshed'} skill projections")


if __name__ == "__main__":
    main()

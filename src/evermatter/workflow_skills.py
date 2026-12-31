"""Workflow-skill manifest helpers.

The canonical skill documents live inside the shipped `_Schema/` scaffold so
`evermatter init`, `evermatter install-skill`, and `bootstrap()` all describe the same
product surface.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection
from pathlib import Path
from typing import Any

from . import bounded_yaml, semantic_authoring
from .vault import SHIPPED_SCHEMA_DIRNAME

#: The core skill's name, and the prefix of every workflow skill's name in the index.
CORE_SKILL_NAME = "evermatter"
#: The name that core skill and the prefix of those workflow skills carried before the rename.
LEGACY_SKILL_NAME = "exomem"
WORKFLOW_SKILLS_DIR = Path(__file__).parent / "_scaffold" / "_Schema" / "workflow-skills"
WORKFLOW_SKILLS_INDEX = WORKFLOW_SKILLS_DIR / "index.yaml"


def _schema_root(schema_root: Path | None = None) -> Path:
    return Path(schema_root) if schema_root is not None else WORKFLOW_SKILLS_DIR.parent


def _skill_names(schema_root: Path) -> list[str]:
    index = schema_root / "workflow-skills" / "index.yaml"
    data = bounded_yaml.safe_load(index.read_text(encoding="utf-8")) or {}
    skills = data.get("skills")
    if not isinstance(skills, list):
        raise ValueError("workflow skill index must contain a skills list")
    return [str(skill["name"]) for skill in skills if isinstance(skill, dict) and skill.get("name")]


def contract_sources(schema_root: Path | None = None) -> tuple[tuple[str, Path], ...]:
    """Return the canonical skill contract inputs in deterministic path order."""
    root = _schema_root(schema_root)
    sources = [("SKILL.md", root / "SKILL.md")]
    sources.extend(
        (f"references/{path.name}", path)
        for path in sorted((root / "references").glob("*.md"))
    )
    sources.extend(
        (f"workflow-skills/{name}/SKILL.md", root / "workflow-skills" / name / "SKILL.md")
        for name in _skill_names(root)
    )
    return tuple(sources)


def _frontmatter_parts(text: str, source: Path) -> tuple[str, str, str]:
    if not text.startswith("---\n"):
        raise ValueError(f"{source}: missing frontmatter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError(f"{source}: missing frontmatter")
    return text[:4], text[4:end], text[end:]


def skills_digest(schema_root: Path | None = None) -> str:
    """Hash the text of every skill, so that evaluation evidence names the exact text it ran on.

    No skill carries this value: one edited word would change it in every skill, and any two branches that edit a
    skill would conflict.
    """
    payload = {
        relative: source.read_text(encoding="utf-8").replace("\r\n", "\n")
        for relative, source in contract_sources(schema_root)
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def skill_contract() -> str | None:
    """The ``metadata.skill_contract`` of a skill packaged with this server: its release.

    None when the install names no release; then no skill can prove that it is this server's.
    """
    from . import package_skills

    release = package_skills.release_version()
    return None if release == package_skills.RELEASE_PLACEHOLDER else release


def validate_skill_contract(schema_root: Path | None = None) -> None:
    """Reject a source skill that does not leave its ``metadata.skill_contract`` for packaging to fill."""
    from .package_skills import RELEASE_PLACEHOLDER

    for _, source in contract_sources(schema_root):
        if source.name != "SKILL.md":
            continue
        text = source.read_text(encoding="utf-8").replace("\r\n", "\n")
        frontmatter = bounded_yaml.safe_load(_frontmatter_parts(text, source)[1]) or {}
        metadata = frontmatter.get("metadata") if isinstance(frontmatter, dict) else None
        if not isinstance(metadata, dict) or metadata.get("skill_contract") != RELEASE_PLACEHOLDER:
            raise ValueError(f"{source}: metadata.skill_contract must be {RELEASE_PLACEHOLDER}")


def load_index() -> dict[str, Any]:
    """Load the packaged workflow-skill index."""
    if not WORKFLOW_SKILLS_INDEX.is_file():
        raise FileNotFoundError(
            f"workflow skill index missing at {WORKFLOW_SKILLS_INDEX} "
            "(is the Evermatter install intact?)"
        )
    data = bounded_yaml.safe_load(WORKFLOW_SKILLS_INDEX.read_text(encoding="utf-8")) or {}
    skills = data.get("skills")
    if not isinstance(skills, list):
        raise ValueError("workflow skill index must contain a skills list")
    return data


def list_skills() -> list[dict[str, Any]]:
    """Return workflow-skill manifest entries in configured order."""
    return list(load_index()["skills"])


def earlier_skill_names(name: str) -> list[str]:
    """Every name that an installed copy of the core or workflow skill ``name`` may still carry.

    These are its ``former_names`` in the index, oldest first, and the ``exomem`` spelling of its
    oldest name. A later name never shipped under ``exomem``, so a folder that carries it is the
    user's own.
    """
    former = [str(old) for skill in list_skills() if skill["name"] == name for old in skill.get("former_names", [])]
    oldest = former[0] if former else name
    return [*former, LEGACY_SKILL_NAME + oldest.removeprefix(CORE_SKILL_NAME)]


def source_dir(name: str) -> Path:
    """Return the packaged source directory for one workflow skill."""
    return WORKFLOW_SKILLS_DIR / name


def is_standalone_authoring(name: str) -> bool:
    """Return whether a workflow can author or change an active compiled note."""
    return any(
        str(skill["name"]) == name and skill.get("standalone_authoring") is True
        for skill in list_skills()
    )


#: Where a workflow skill reads the canonical authoring contract: the reference shipped beside it.
AUTHORING_REFERENCE = "references/semantic-authoring.md"


def validate_contract_projection(
    name: str,
    skill_dir: Path,
    *,
    core: bool = False,
) -> None:
    """Reject a skill whose authoring contract is missing, drifted or copied.

    The core skill ships the canonical contract once, in its reference file. A standalone
    authoring workflow links that reference instead of carrying a second copy in its body.
    """
    concise = semantic_authoring.render_concise()
    if core:
        validate_skill_contract(skill_dir)
        reference = Path(skill_dir) / AUTHORING_REFERENCE
        text = reference.read_text(encoding="utf-8") if reference.is_file() else ""
        if text.count(concise) != 1:
            raise ValueError(f"{name} must ship the canonical semantic authoring contract once in {AUTHORING_REFERENCE}")
        return
    if not is_standalone_authoring(name):
        return
    text = (Path(skill_dir) / "SKILL.md").read_text(encoding="utf-8")
    if concise in text:
        raise ValueError(f"{name} copies the semantic authoring contract; link {AUTHORING_REFERENCE} instead")
    if f"({AUTHORING_REFERENCE})" not in text:
        raise ValueError(f"{name} must link the semantic authoring contract at {AUTHORING_REFERENCE}")


def bootstrap_entries(unserved: Collection[str] = ()) -> list[dict[str, Any]]:
    """Return compact, public-safe workflow-skill metadata for bootstrap().

    A skill that rests on one of the ``unserved`` tools, by its ``needs`` in the index, is left out.
    """
    entries: list[dict[str, Any]] = []
    for skill in list_skills():
        if skill.get("needs") in unserved:
            continue
        name = str(skill["name"])
        entries.append(
            {
                "name": name,
                "purpose": str(skill.get("purpose", "")),
                "triggers": [str(t) for t in skill.get("triggers", [])],
                # Vault-relative, and it moved out of the note namespace with
                # the rest of the shipped markdown (#488). A stale path here is
                # not a cosmetic defect: it is the address the agent is told to
                # read the skill from.
                "path": f"{SHIPPED_SCHEMA_DIRNAME}/schema/workflow-skills/{name}/SKILL.md",
            }
        )
    return entries

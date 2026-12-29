"""Bind a repository or a working folder to a project: the one-field edit of an existing project registry entry.

`project_keys` only ever adds a whole new entry. A binding adds or removes one value in the `repositories:` list
(the normalised remote of a repository) or in the `workspaces:` list (the key of a working folder) of an entry
that already exists, and leaves every other byte of the registry as the owner wrote it, comments included. The
edit follows the key registration's route: a pure plan that names the change, then one guarded write
(`batch_atomic_write`, which commits through the store when the vault is a store-mode vault) of the planned text.

The CLI (`evermatter project bind`) and the service (`schema.bind_project` and its sibling operations) call the
same core, so a person and an agent bind through one rule. A target is a remote URL or an absolute folder path;
this module derives the key from it with `repository_identity`, the same derivation that the retrieve hook runs on
the session's side. A folder key is the hash of a path on one machine, so a folder binding holds on that machine alone.

The edit splices the text at the positions that the YAML composer reports, then parses the result and compares it
with the registry it started from. A splice that changed anything beyond the one list is refused, so a shape the
splice does not understand costs the owner a hand edit, never the registry's other entries.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import yaml

from . import bounded_yaml, project_keys, repository_identity
from .vault import PathGuardError, PlannedWrite, batch_atomic_write, read_guarded_text

#: The two ways of naming what a binding lists, for the sentences that report it.
KIND_REPOSITORY = "repository"
KIND_FOLDER = "folder"


#: The bare `host/owner/repo` spelling that a registry lists: a host name whose last label is letters, then two path
#: segments. It checks the shape of a field, so a relative path such as `notes.d/atlas` is no remote.
_BARE_REMOTE = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}/[^/]+/[^/]+")


class ProjectBindingError(ValueError):
    """A binding the registry cannot take, with a code and what to change."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Target:
    """What a binding names: a repository's remote or a working folder.

    `field` is the registry list that holds it, `value` what that list holds (the normalised remote, or the folder's
    key) and `label` what a sentence calls it: the remote, or the folder's own path.
    """

    field: str
    value: str
    label: str

    @property
    def kind(self) -> str:
        return KIND_REPOSITORY if self.field == project_keys.BINDING_REPOSITORIES else KIND_FOLDER

    @property
    def noun(self) -> str:
        return f"the repository {self.label}" if self.kind == KIND_REPOSITORY else f"the folder {self.label}"

    def matches(self, written: str) -> bool:
        """Whether one string of the registry's list is this target, however it was spelled."""
        if self.kind == KIND_REPOSITORY:
            return repository_identity.normalise_remote(written) == self.value
        return written.strip().lower() == self.value


def parse_target(text: str) -> Target:
    """A remote URL or an absolute folder path as the registry lists it, or a refusal that names both forms.

    A remote is told by its format (`scheme://`, `user@host:path`, `host/owner/repo`), a folder by the form of an
    absolute path (POSIX or a Windows drive); neither judges what the text means. A relative path names no folder,
    because nothing says where it starts, and is refused even when its first segment holds a dot. The folder is
    taken as the root as written, after its separators are normalised: the service cannot see the machine that the
    folder is on, so the key is only as good as the path sent. Send the real path, with symlinks resolved, as the
    retrieve hook's own derivation sees it.
    """
    text = str(text).strip()
    remote = repository_identity.normalise_remote(text) if text else None
    bare = "://" not in text and ":" not in text
    if remote and (not bare or _BARE_REMOTE.match(remote)):
        return Target(project_keys.BINDING_REPOSITORIES, remote, remote)
    root = _absolute_folder(text)
    if root:
        return Target(project_keys.BINDING_WORKSPACES, repository_identity.workspace_key(root, probe=False), root)
    raise ProjectBindingError(
        "TARGET_UNRECOGNISED",
        "a binding names a repository by its remote URL (such as `https://github.com/acme/atlas` or "
        "`git@github.com:acme/atlas.git`) or a working folder by its absolute path. Send one of those as `target`.",
    )


def _absolute_folder(text: str) -> str | None:
    """The normalised absolute path `text` names, in POSIX or Windows form, else None."""
    if PurePosixPath(text).is_absolute():
        return posixpath.normpath(text)
    if PureWindowsPath(text).drive and PureWindowsPath(text).is_absolute():
        return ntpath.normpath(text)
    return None


def recall_folder(text: str) -> tuple[str, str | None] | None:
    """The folder key that a recall's absolute `workspace` path stands for, and its repository key when found.

    The key comes from the same path normalisation as a binding, so a path that binds also recalls. Only a folder on
    this machine is probed for its root and repository, and never a network share: probing one would make the service
    connect out with its own credentials. Anything that is no absolute path gives None and stays as sent.
    """
    root = _absolute_folder(str(text).strip())
    if not root:
        return None
    # Windows reads any two leading separators as a share, mixed ones too.
    if root[:2].replace("\\", "/") == "//" or not os.path.isdir(root):
        return repository_identity.workspace_key(root, probe=False), None
    return folder_target(root).value, repository_identity.repository_key_for(root)


def folder_target(cwd: str) -> Target:
    """The binding target of the folder a session works in, as the retrieve hook derives it on this machine."""
    root = repository_identity.workspace_root(cwd)
    return Target(project_keys.BINDING_WORKSPACES, repository_identity.workspace_key(root, probe=False), root)


@dataclass(frozen=True, slots=True)
class BindingPlan:
    """What one bind or unbind changes. `projects` is empty when the registry already says so."""

    target: Target
    projects: tuple[str, ...]
    writes: tuple[PlannedWrite, ...]
    domainless: bool = False  # a bind to a project that has no domain, so no profile is served for it yet

    @property
    def changed(self) -> bool:
        return bool(self.writes)


def plan_bind(vault_root: Path, project: str, target: str | Target) -> BindingPlan:
    """Plan listing `target` on `project`. Refuses an unknown project and a target that another project lists."""
    target = target if isinstance(target, Target) else parse_target(target)
    text, guard, registry = _read(vault_root)
    if project not in registry.project_to_folder:
        known = ", ".join(registry.keys)
        raise ProjectBindingError(
            "PROJECT_UNKNOWN",
            f"project {project!r} is not in the project registry (registered: {known}). "
            "Bind a registered project, or save a note under the new key first.",
        )
    listed = registry.binding_lists(target.field)
    others = tuple(name for name in registry.binding_listings(target.field).get(target.value, ()) if name != project)
    if others:
        raise ProjectBindingError(
            "REPOSITORY_LISTED_ELSEWHERE",
            f"{target.noun} is already listed on project {others[0]}. Remove it from {others[0]} first: call "
            "`manage_memory` with operation `schema.unbind_project` and the same `target`, or run "
            "`evermatter project unbind` in the repository or folder. Then bind it again.",
        )
    domainless = not _has_domain(vault_root, registry, project)
    if target.value in listed.get(project, ()):
        return BindingPlan(target, (), (), domainless)
    edited = _with_value(text, project, target)
    expected = {project: (*listed.get(project, ()), target.value)}
    return replace(_plan(vault_root, guard, registry, edited, target, expected), domainless=domainless)


def _has_domain(vault_root: Path, registry: project_keys.ProjectRegistry, project: str) -> bool:
    """Whether the project names a domain, by a `domain:` entry or by a project topic carrier."""
    # Imported here: `vocabulary_topics` imports `project_keys`, which this module imports first.
    from . import vocabulary_topics

    return bool(registry.domains_for(project)) or bool(vocabulary_topics.project_carried_topics(vault_root).get(project))


def plan_unbind(vault_root: Path, target: str | Target) -> BindingPlan:
    """Plan removing `target` from every project that lists it. A target that none lists changes nothing."""
    target = target if isinstance(target, Target) else parse_target(target)
    text, guard, registry = _read(vault_root)
    listed = registry.binding_listings(target.field).get(target.value, ())
    if not listed:
        return BindingPlan(target, (), ())
    edited = text
    for project in listed:
        edited = _without_value(edited, project, target)
    expected = {
        project: tuple(item for item in registry.binding_lists(target.field)[project] if item != target.value)
        for project in listed
    }
    return _plan(vault_root, guard, registry, edited, target, expected)


def apply(vault_root: Path, plan: BindingPlan) -> None:
    """Write the plan. The route is key registration's: one guarded atomic write of the registry."""
    if plan.writes:
        batch_atomic_write(plan.writes, vault_root=vault_root)


def outcome(action: str, plan: BindingPlan, *, project: str | None = None, applied: bool) -> dict[str, Any]:
    """The result of a bind or unbind, led by a sentence that an agent can repeat to the person as it stands.

    `action` is `bind` or `unbind`; `applied` is False for a preview, which writes nothing.
    """
    noun = plan.target.noun
    where = ", ".join(plan.projects)
    if action == "bind":
        said = (
            f"{noun[0].upper()}{noun[1:]} is already bound to project {project}."
            if not plan.changed
            else f"{'Bound' if applied else 'Would bind'} {noun} to project {project}."
        )
        if plan.domainless:
            said += (
                f" No profile is served for it until project {project} has a domain: add `domain: <domain key>` to "
                "its entry in the project registry, or give its pages a project topic carrier."
            )
    else:
        said = (
            f"{noun[0].upper()}{noun[1:]} is bound to no project."
            if not plan.changed
            else f"{'Removed' if applied else 'Would remove'} {noun} from project {where}."
        )
    return {
        "outcome": said,
        "changed": plan.changed,
        "applied": applied and plan.changed,
        "target": {"kind": plan.target.kind, "label": plan.target.label},
        "projects": list(plan.projects),
    }


def _read(vault_root: Path):
    root = Path(vault_root)
    relpath = project_keys.registry_relpath(root)
    path = root / relpath
    try:
        text, guard = read_guarded_text(root, path)
        parsed = bounded_yaml.safe_load(text)
    except FileNotFoundError:
        raise ProjectBindingError(
            "PROJECT_REGISTRY_MISSING", f"{relpath} does not exist, so no project is registered."
        ) from None
    except (OSError, PathGuardError, UnicodeError, yaml.YAMLError) as error:
        raise ProjectBindingError(
            "PROJECT_REGISTRY_UNREADABLE", f"{relpath} cannot be read ({error}); repair it first."
        ) from None
    registry = project_keys._registry_from_data(parsed)  # noqa: SLF001 - the same parse that the loader runs
    if registry is None:
        raise ProjectBindingError(
            "PROJECT_REGISTRY_UNREADABLE", f"{relpath} has no `projects:` mapping; repair it first."
        )
    return text, guard, registry


def _plan(vault_root, guard, registry, edited, target: Target, expected) -> BindingPlan:
    _require_only_the_lists_changed(registry, edited, target.field, expected)
    path = Path(vault_root) / project_keys.registry_relpath(Path(vault_root))
    return BindingPlan(target, tuple(expected), (PlannedWrite(path, edited, guard=guard),))


def _require_only_the_lists_changed(
    before: project_keys.ProjectRegistry, text: str, field: str, expected: dict[str, tuple[str, ...]],
) -> None:
    """Parse the edited text and refuse it unless it differs from `before` in the named lists alone."""
    try:
        after = project_keys._registry_from_data(bounded_yaml.safe_load(text))  # noqa: SLF001 - the same parse that the loader runs
    except yaml.YAMLError:
        after = None  # a splice that no longer parses, such as one beside a block scalar, is the same refusal below
    other = next(name for name in project_keys.BINDING_FIELDS if name != field)
    same = (
        after is not None
        and after.project_to_folder == before.project_to_folder
        and after.project_to_category == before.project_to_category
        and after.tenant_scoped == before.tenant_scoped
        and after.project_to_domains == before.project_to_domains
        and after.binding_lists(other) == before.binding_lists(other)
        and after.binding_lists(field) == {
            **{name: values for name, values in before.binding_lists(field).items() if name not in expected},
            **{name: values for name, values in expected.items() if values},
        }
    )
    if not same:
        raise ProjectBindingError(
            "PROJECT_ENTRY_SHAPE",
            f"the registry entry for {', '.join(expected)} is written in a shape that cannot be edited safely. "
            f"List the value under `{field}:` in the project registry by hand.",
        )


def _entry(text: str, project: str, field: str):
    """The key node of `project`'s registry entry and its block mapping, or a refusal for any other shape."""
    root = bounded_yaml.compose(text, Loader=yaml.SafeLoader)
    for _, projects in _pairs(root, "projects"):
        for key, entry in _pairs(projects, project):
            if isinstance(entry, yaml.MappingNode) and not entry.flow_style:
                return key, entry
            raise ProjectBindingError(
                "PROJECT_ENTRY_SHAPE",
                f"project {project!r} is written as a short or inline entry. Rewrite it as a block mapping, "
                f"or list the value under `{field}:` by hand.",
            )
    raise ProjectBindingError("PROJECT_UNKNOWN", f"project {project!r} is not in the project registry.")


def _pairs(node, name: str):
    if isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            if isinstance(key, yaml.ScalarNode) and key.value == name:
                yield key, value


def _written(text: str, project: str, field: str) -> list[str]:
    """The strings that `project`'s list holds as written, for a list or a single value."""
    value = bounded_yaml.safe_load(text)["projects"][project].get(field)
    return [item for item in (value if isinstance(value, list) else [value]) if isinstance(item, str)]


def _leaf_end(node) -> int:
    """The end of the last scalar below `node`: exact, where a block collection's own end runs past comments."""
    if isinstance(node, yaml.ScalarNode):
        return node.end_mark.index
    children = node.value if isinstance(node, yaml.SequenceNode) else [part for pair in node.value for part in pair]
    return max(_leaf_end(child) for child in children)


def _line_start(text: str, index: int) -> int:
    return text.rfind("\n", 0, index) + 1


def _line_end(text: str, index: int) -> int:
    """The index after the newline of the line holding `index`, or the text's end for a last line without one."""
    end = text.find("\n", index)
    return len(text) if end < 0 else end + 1


def _flow(items: list[str]) -> str:
    return yaml.safe_dump(items, default_flow_style=True, width=1 << 16, allow_unicode=True).strip()


def _with_value(text: str, project: str, target: Target) -> str:
    field, value = target.field, target.value
    newline = "\r\n" if "\r\n" in text else "\n"
    _, entry = _entry(text, project, field)
    pair = next(iter(_pairs(entry, field)), None)
    if pair is None:
        indent = " " * entry.value[0][0].start_mark.column
        at = _line_end(text, _leaf_end(entry))
        lead = "" if text[:at].endswith("\n") else newline
        return text[:at] + lead + f"{indent}{field}:{newline}{indent}  - {value}{newline}" + text[at:]
    _, node = pair
    if isinstance(node, yaml.SequenceNode) and not node.flow_style and node.value:
        first = node.value[0].start_mark.index
        line = text[_line_start(text, first):first]
        indent = line[: len(line) - len(line.lstrip())]
        at = _line_end(text, _leaf_end(node))
        lead = "" if text[:at].endswith("\n") else newline
        return text[:at] + lead + f"{indent}- {value}{newline}" + text[at:]
    # A flow list, a single value or an empty field: write the whole value again as a flow list.
    start, end = node.start_mark.index, node.end_mark.index
    gap = " " if start == end else ""
    return text[:start] + gap + _flow([*_written(text, project, field), value]) + text[end:]


def _without_value(text: str, project: str, target: Target) -> str:
    field = target.field
    _, entry = _entry(text, project, field)
    pair = next(iter(_pairs(entry, field)), None)
    if pair is None:
        return text
    key, node = pair
    if isinstance(node, yaml.SequenceNode) and not node.flow_style and node.value:
        doomed = [item for item in node.value if isinstance(item, yaml.ScalarNode) and target.matches(item.value)]
        if len(doomed) == len(node.value):
            return text[:_line_start(text, key.start_mark.index)] + text[_line_end(text, _leaf_end(node)):]
        for item in reversed(doomed):
            text = text[:_line_start(text, item.start_mark.index)] + text[_line_end(text, item.end_mark.index):]
        return text
    written = _written(text, project, field)
    kept = [item for item in written if not target.matches(item)]
    if len(kept) == len(written):
        return text
    if not kept:
        return text[:_line_start(text, key.start_mark.index)] + text[_line_end(text, max(node.end_mark.index, key.end_mark.index)):]
    return text[:node.start_mark.index] + _flow(kept) + text[node.end_mark.index:]

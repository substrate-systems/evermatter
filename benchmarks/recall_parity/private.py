"""Where a run may write, and how: owner-only, immutable, never a tracked path."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import IO, Any

#: Variables that point git at a repository other than the one around the directory asked about.
_GIT_REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_CEILING_DIRECTORIES",
)


class PrivateDirError(ValueError):
    """The chosen directory could end up in a commit."""


def valid_name(name: str) -> bool:
    """Whether ``name`` may name an arm or a run: letters, digits, ``-`` and ``_``, as a file name part."""
    return bool(name) and name.replace("-", "").replace("_", "").isalnum()


def _git(directory: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_REPOSITORY_VARIABLES}
    # English diagnostics for the one message read below, and a repository discovery
    # that crosses a mount point, so a mount inside a work tree still counts as inside it.
    env.update(LC_ALL="C", GIT_DISCOVERY_ACROSS_FILESYSTEM="1")
    try:
        return subprocess.run(
            ["git", "-C", str(directory), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
    except OSError:
        raise PrivateDirError(
            "git is needed to check the private directory and did not run"
        ) from None


def _inside_work_tree(directory: Path) -> bool:
    result = _git(directory, "rev-parse", "--is-inside-work-tree")
    if result.returncode == 0:
        return result.stdout.strip() == "true"
    # Git's fixed diagnostic for "no repository here". Any other failure (for example a
    # repository owned by someone else) leaves the answer unknown, and unknown is refused.
    if "not a git repository" in result.stderr:
        return False
    raise PrivateDirError("git could not tell whether the private directory is inside a work tree")


def private_root(path: str | Path) -> Path:
    """Resolve the private directory, refusing a place a commit could reach.

    Real queries must never reach a commit. A directory in no git work tree is
    safe by construction. One inside any work tree, this checkout or another, is
    safe only where git itself reports it ignored, so the rules stay in the
    ``.gitignore`` files and are never copied here. Wrongly firing costs the
    operator one different path.
    """

    root = Path(path).expanduser().resolve()
    # The directory may not exist yet; its nearest existing ancestor sits in the same work tree.
    anchor = root
    while not anchor.exists():
        anchor = anchor.parent
    if not anchor.is_dir():
        anchor = anchor.parent
    # Git discovery can stop at an inner bare repository. An outer checkout
    # still has a worktree marker and can stage files under that bare repository.
    enclosing = [anchor, *(parent for parent in anchor.parents if (parent / ".git").exists())]
    checked: set[Path] = set()
    for directory in enclosing:
        if not _inside_work_tree(directory):
            continue
        top = _git(directory, "rev-parse", "--show-toplevel")
        if top.returncode != 0:
            raise PrivateDirError("git could not identify the enclosing work tree")
        checkout = Path(top.stdout.rstrip("\n"))
        if checkout in checked:
            continue
        # A trailing separator marks the target as a directory, so a rule such as
        # "private/" matches a directory that does not exist yet.
        ignored = _git(checkout, "check-ignore", "-q", f"{root}{os.sep}").returncode == 0
        if not ignored and not any(_tracked_gitlink(checkout, child) for child in checked):
            raise PrivateDirError(
                "the private directory is inside a git work tree and is not git-ignored; "
                "choose a directory outside every repository or one that .gitignore excludes"
            )
        checked.add(checkout)
    return root


def _tracked_gitlink(checkout: Path, child: Path) -> bool:
    if not child.is_relative_to(checkout):
        return False
    relative = child.relative_to(checkout).as_posix()
    result = _git(
        checkout, "--literal-pathspecs", "ls-files", "-z", "--format=%(objectmode)%x09%(path)",
        "--", relative,
    )
    # Git's index stores a tracked submodule as one 160000 entry. The outer
    # checkout cannot stage its files; its own worktree has already checked them.
    return result.returncode == 0 and result.stdout == f"160000\t{relative}\0"


def open_new(path: Path, *, overwrite: bool = False) -> IO[str]:
    """Create ``path`` owner-only. Artifacts are immutable unless ``overwrite`` is set."""

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if overwrite else os.O_EXCL)
    return os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8", newline="\n")


def write_json(path: Path, value: Any, *, overwrite: bool = False) -> None:
    with open_new(path, overwrite=overwrite) as handle:
        handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    with open_new(path) as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]

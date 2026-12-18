"""A session's identity for binding: its repository's `origin` remote, or its working folder, hashed.

A project's registry entry lists the remotes of its repositories (`repositories:`) and the keys of
its working folders (`workspaces:`). The retrieve hook sends `repository`, the key of the session's
own `origin`, and `workspace`, the key of its working folder, so a recall can tell which project a
session works on without a remote or a path ever travelling.

The hook runs without the installed package. `scripts/refresh-skill-contract.py` embeds the
functions of this module that it needs between the `GENERATED REPOSITORY KEY` markers of the hook,
so this module is the one place the rule lives. Each embedded function therefore uses only the
standard-library modules that the hook imports at its top (`configparser`, `hashlib`, `os`, `stat`) and the
constants below. The cloud build refuses a hook that imports a network module, `urllib` included, so a URL is
split by its delimiters here, not by `urllib.parse`.

The service derives the same keys from what a binding names, a remote URL or an absolute folder path,
so the key never has to be computed by an agent. A key is a pseudonym: it keeps the remote and the path out
of transport and logs, but anyone who holds a candidate can hash it and compare. It carries no salt, so the
same remote gives the same key for every owner.
"""

from __future__ import annotations

import configparser
import hashlib
import os
import stat

#: The label the repository key is derived under. Changing it re-keys every repository, which costs
#: each bound project its binding until the keys are re-derived.
REPOSITORY_KEY_LABEL = "exomem-repository-key-v1"
REPOSITORY_KEY_HEX = 24
#: The label of a working folder's key, the one the retrieve hook sends as `workspace`. It keeps its bytes: stored
#: data derives from it, and changing it re-keys every workspace thread and every folder binding.
WORKSPACE_KEY_LABEL = "exomem-workspace-key-v1"
WORKSPACE_KEY_HEX = 24
#: A git config larger than this is not read: it only ever holds a handful of short lines.
_GIT_CONFIG_MAX_BYTES = 262144
#: A recall names at most this many touched repositories in `repositories`, each a remote URL or a key of at most this
#: many characters. The hook embeds the first, so it names no more than the service accepts, and it sends keys, which are short.
MAX_TOUCHED_REPOSITORIES = 4
MAX_REPOSITORY_CHARS = 512


def normalise_remote(url: str) -> str | None:
    """`host/path` of a remote URL in lower case, or None when it names no network repository.

    The result has no scheme, credentials, port or `.git` suffix, so every spelling of one
    remote (`git@host:owner/repo.git`, `https://host/owner/repo`) gives one value, and a value that
    is already normalised gives itself. A local path and a `file://` URL name no remote and give None. This parses a URL's format, it never
    decides what a person meant.
    """
    text = str(url).strip()
    if not text:
        return None
    if "://" in text:
        scheme, _, rest = text.partition("://")
        if scheme.lower() == "file":
            return None
        authority, _, path = rest.partition("/")
        path = path.partition("?")[0].partition("#")[0]
        host = authority.rpartition("@")[2]
        if host.startswith("["):
            # A bracketed IPv6 host keeps its colons; an unclosed bracket is no host.
            if "]" not in host:
                return None
            host = host[: host.index("]") + 1]
        else:
            host = host.partition(":")[0]
    elif ":" in text:
        # The scp-like form `[user@]host:path`.
        authority, _, path = text.partition(":")
        host = authority.rpartition("@")[2]
        # A one-letter host is a Windows drive, and a slash before the colon is a local path.
        if "/" in authority or len(host) < 2:
            return None
    else:
        # `host/path`, the form a registry lists. A local path has no dot in its first segment or none before it.
        host, _, path = text.partition("/")
        if "." not in host or host.startswith("."):
            return None
    host = host.strip().lower()
    path = path.strip().strip("/").removesuffix(".git").strip("/").lower()
    return f"{host}/{path}" if host and path else None


def repository_key(remote: str) -> str:
    """The key of a normalised remote: sha256 over the label and the remote, cut to 24 hex characters."""
    material = f"{REPOSITORY_KEY_LABEL}\0{remote}".encode("utf-8", "surrogatepass")
    return hashlib.sha256(material).hexdigest()[:REPOSITORY_KEY_HEX]


def workspace_root(cwd: str) -> str:
    """The git top-level `cwd` is in (the nearest ancestor holding a `.git`
    entry, a directory or a worktree's file), else `cwd` itself. A walk up
    the directory chain, never a subprocess."""
    try:
        here = os.path.realpath(cwd)
    except (OSError, ValueError):
        return cwd
    probe = here
    while True:
        if os.path.lexists(os.path.join(probe, ".git")):
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            return here
        probe = parent


def workspace_key(cwd: str, *, probe: bool = True) -> str:
    """The workspace key: a hash of the session's project, never its path.

    sha256 over a fixed label and the git top-level (or the directory itself
    outside a repository), cut to 24 hex characters. Two sessions in one
    project share it; a worktree is its own project. A key is tied to the
    machine's path, so a folder binding holds on that machine alone.
    `probe=False` takes `cwd` as the root without looking at the filesystem:
    the service derives a key for a path on a machine that it cannot see.
    """
    if not cwd:
        return ""
    root = workspace_root(str(cwd)) if probe else str(cwd)
    material = f"{WORKSPACE_KEY_LABEL}\0{root}".encode("utf-8", "surrogatepass")
    return hashlib.sha256(material).hexdigest()[:WORKSPACE_KEY_HEX]


def _read_regular(path: str, limit: int) -> str | None:
    """The first `limit` bytes of a regular file as text, else None.

    This runs on the prompt thread, and a FIFO or a device named like a git file would stall it. `O_NONBLOCK` makes
    the open of a FIFO return, and the opened descriptor's own mode decides, so a swap after the open changes nothing.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return None
    try:
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return None
            return handle.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def _git_config_path(cwd: str) -> str | None:
    """The git config that `cwd`'s repository shares: found by walking up, reading no process.

    The nearest ancestor with a `.git` entry is the repository. A worktree's `.git` is a file
    naming its own git directory, whose `commondir` file points at the main one that holds the
    remotes.
    """
    try:
        probe = os.path.realpath(cwd)
        while not os.path.lexists(os.path.join(probe, ".git")):
            parent = os.path.dirname(probe)
            if parent == probe:
                return None
            probe = parent
        git = os.path.join(probe, ".git")
        if not os.path.isdir(git):
            pointer = (_read_regular(git, 4096) or "").strip()
            if not pointer.startswith("gitdir:"):
                return None
            git = os.path.join(probe, pointer[len("gitdir:"):].strip())
            common = _read_regular(os.path.join(git, "commondir"), 4096)
            if common is not None:
                git = os.path.join(git, common.strip())
        return os.path.join(git, "config")
    except (OSError, ValueError):
        return None


def origin_remote(cwd: str) -> str | None:
    """The normalised `origin` remote of the repository that holds `cwd`, or None.

    It reads the git config file with a configparser, which understands the format, and never
    starts a subprocess. A missing repository, a missing `origin`, an unreadable or non-regular
    file or a config it cannot parse all give None.
    """
    path = _git_config_path(cwd)
    text = _read_regular(path, _GIT_CONFIG_MAX_BYTES) if path is not None else None
    if text is None:
        return None
    try:
        config = configparser.RawConfigParser(
            strict=False,
            interpolation=None,
            delimiters=("=",),
            inline_comment_prefixes=("#", ";"),
            allow_no_value=True,
        )
        config.read_string(text)
        url = config.get('remote "origin"', "url", fallback=None)
    except (ValueError, configparser.Error):
        return None
    return normalise_remote(url.strip().strip('"')) if url else None


def repository_key_for(cwd: str) -> str | None:
    """The key of `cwd`'s repository, or None when it has no `origin` remote that names a network repository."""
    remote = origin_remote(cwd)
    return repository_key(remote) if remote else None


def touched_repositories(values: object) -> tuple[str, ...]:
    """The repositories a recall names, each once and in the order given, or a `ValueError` that names the limit.

    Checked before any read, on every door: at most `MAX_TOUCHED_REPOSITORIES` strings of at most
    `MAX_REPOSITORY_CHARS` characters each. A value that is no list of strings is refused the same way, because an
    older service that took a list-typed `repository` would turn it into text and match nothing.
    """
    if values is None:
        return ()
    if (
        not isinstance(values, (list, tuple))
        or len(values) > MAX_TOUCHED_REPOSITORIES
        or not all(isinstance(value, str) and len(value) <= MAX_REPOSITORY_CHARS for value in values)
    ):
        raise ValueError(
            f"INVALID_REPOSITORIES: `repositories` takes at most {MAX_TOUCHED_REPOSITORIES} strings of at most "
            f"{MAX_REPOSITORY_CHARS} characters each, the remote URLs of the repositories the task works in; "
            "name fewer, most recently touched first"
        )
    return tuple(dict.fromkeys(values))


def is_key(text: str) -> bool:
    """Whether `text` has the shape of a key: 24 lower-case hex characters. A format check, not a meaning."""
    return len(text) == REPOSITORY_KEY_HEX and all(char in "0123456789abcdef" for char in text)


def repository_key_of(value: str) -> str | None:
    """The repository key that a caller's `repository` stands for: a key itself, or a remote URL that gives one.

    An agent cannot compute a key, so it may send the remote it works on instead. Anything else names no repository.
    """
    text = str(value).strip().lower()
    if is_key(text):
        return text
    remote = normalise_remote(str(value))
    return repository_key(remote) if remote else None

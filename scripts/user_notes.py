"""User notes: one plain sentence and a short title per user-visible change, assigned to releases from the version tags.

Two subcommands share one definition of a note (openspec change tell-users-whats-new):

  check     The pull-request check. A feat, fix or perf pull request adds a `user-notes/*.md`
            file or has the body line `User note: none`. A note that the pull request adds or
            changes must have the right shape: a title in YAML front matter and one plain
            sentence, under a file name that no earlier note had. It never judges a note's wording.
  generate  The release build. It gives each note to the earliest version tag whose history
            contains the commit that added the file, and a note in no tag to the version being
            built. It writes the notes file that the cell image carries, in the format that
            `src/evermatter/release_notes_format.py` defines and the cell reads.

Each release's reconciliation writes its notes into its changelog entry and deletes their files
(`released_paths`, scripts/release_cuts.py), so `generate` reads released notes from the release
tags' trees, not only from the head.

A note file is front matter between two `---` lines, then the sentence:

    ---
    title: Batch moves and renames finish
    group: save
    ---
    Asking your assistant to move or rename a batch of pages now finishes.

PyYAML reads the front matter, so both jobs that run this script install it. `generate` accepts a file
with no front matter (a note merged without the check) and gives it a null title.

`group` says what the note is about, one of the format's `GROUPS`. The notes written before groups have
theirs in `released_note_groups.json`, by file name; the file can go once `KEEP_RELEASES` newer releases have notes.

Run `check` from the trusted base revision and read the pull request only as data.
`generate` needs the full history and the version tags: a shallow clone would date every
note wrongly, so it refuses one.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

NOTES_DIR = "user-notes"
NOTE_MAX_CHARS = 200
TITLE_MAX_CHARS = 48
FRONT_MATTER_FENCE = "---"
QUOTE_ADVICE = 'put the title in double quotes: `title: "Your title"`'
#: The front-matter keys a note may carry.
FRONT_MATTER_KEYS = frozenset({"title", "group"})
KEEP_RELEASES = 20
NO_NOTE_LINE = "user note: none"
ROOT = Path(__file__).resolve().parents[1]
RELEASE_CONFIG = ROOT / "release-please-config.json"
FORMAT_MODULE = ROOT / "src" / "evermatter" / "release_notes_format.py"
EARLIER_GROUPS = ROOT / "scripts" / "released_note_groups.json"

Version = tuple[int, int, int]


def deciding_types(config: Path = RELEASE_CONFIG) -> frozenset[str]:
    """The Conventional Commit types that release-please lists in the changelog: what a user can notice.

    Read from release-please-config.json, so a type added there reaches this check with no second edit.
    """
    try:
        sections = json.loads(config.read_text(encoding="utf-8"))["packages"]["."]["changelog-sections"]
        return frozenset(section["type"] for section in sections if not section.get("hidden", False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"cannot read the changelog sections in {config}: {error}") from error


def _notes_format():
    """The notes file's format, loaded by path: the release build runs this script without the package installed."""
    name = "_release_notes_format"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, FORMAT_MODULE)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # a dataclass resolves its annotations through its module
        try:
            spec.loader.exec_module(module)
        except OSError as error:
            del sys.modules[name]
            raise SystemExit(f"generate: cannot load the notes format from {FORMAT_MODULE}: {error}") from error
    return sys.modules[name]


def _escape(text: str, *, in_property: bool = False) -> str:
    """Escape `text` for a GitHub workflow command, so a file name cannot start a command of its own."""
    text = text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return text.replace(":", "%3A").replace(",", "%2C") if in_property else text


def _warning(path: str, message: str) -> None:
    """A warning that the Actions log shows against `path`. It never fails the build."""
    print(f"::warning file={_escape(path, in_property=True)}::{_escape(message)}")


def is_note_path(path: str) -> bool:
    """A note is a Markdown file directly under `user-notes/`; the authors' README is not one."""
    location = PurePosixPath(path)
    return location.parent == PurePosixPath(NOTES_DIR) and location.suffix == ".md" and location.name != "README.md"


# --------------------------------------------------------------------------
# The shape of a note
# --------------------------------------------------------------------------


def _is_plain_text(text: str) -> bool:
    """Whether CommonMark reads `text` as one paragraph of text and gives back the same characters.

    A parser decides, not a pattern: emphasis, links, code, HTML, entities, lists and headings each
    change the token stream or the text, so none passes.
    """
    from markdown_it import MarkdownIt

    tokens = MarkdownIt("commonmark").parse(text)
    if [token.type for token in tokens] != ["paragraph_open", "inline", "paragraph_close"]:
        return False
    children = tokens[1].children or []
    return all(child.type == "text" for child in children) and "".join(child.content for child in children) == text


@dataclass(frozen=True)
class ParsedNote:
    """A note file read apart: `fields` is the front matter (None when the file has none), `body` the sentence."""

    fields: dict | None
    body: str
    problems: tuple[str, ...] = ()
    raw_title: str | None = None  # an unquoted title's source text to the end of its line, for the read-back check


def parse_note(text: str) -> ParsedNote:
    """Split a note file into its front matter and its body. A fence that opens and never closes is a problem."""
    lines = text.removeprefix("\ufeff").strip().splitlines()  # an editor may add a byte order mark
    if not lines or lines[0].strip() != FRONT_MATTER_FENCE:
        return ParsedNote(None, "\n".join(lines))
    closing = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == FRONT_MATTER_FENCE), None)
    if closing is None:
        return ParsedNote(None, "", (f"the front matter opens with `{FRONT_MATTER_FENCE}` and never closes; add a closing `{FRONT_MATTER_FENCE}` line",))
    import yaml  # the release build installs it beside markdown-it-py (see .github/workflows)

    body = "\n".join(lines[closing + 1 :]).strip()
    source = "\n".join(lines[1:closing])
    try:
        fields = yaml.safe_load(source)
        tree = yaml.compose(source, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return ParsedNote(None, body, (f"the front matter is not valid YAML; {QUOTE_ADVICE}",))
    if fields is None:
        fields = {}
    if not isinstance(fields, dict):
        return ParsedNote(None, body, ("the front matter is not a list of `key: value` lines; write `title: Your title`",))
    return ParsedNote(fields, body, raw_title=_plain_title_source(tree, source))


def _plain_title_source(tree: object, source: str) -> str | None:
    """The source text of an unquoted `title` value, from where the parser says it starts to the end of that line.

    The parser's positions find the key, so an indented or quoted `title` key is found as well. A quoted or
    block value is decoded exactly by YAML and needs no read-back, so it gives None.
    """
    from yaml.nodes import MappingNode, ScalarNode

    if not isinstance(tree, MappingNode):
        return None
    for key, value in tree.value:
        if isinstance(key, ScalarNode) and key.value == "title" and isinstance(value, ScalarNode):
            if value.style is not None or not value.value:
                return None
            return source[value.start_mark.index :].split("\n", 1)[0].strip()
    return None


def title_problems(title: object, raw: str | None = None) -> list[str]:
    """What is wrong with a note's title, in the words an author reads.

    `raw` is the title's source text from its value to the end of its line. YAML cuts a plain value at ` #`, reads `Yes`, `On` and
    numbers as other types, and a quoted value is decoded exactly, so only an unquoted value (the only one with a `raw`) must read back as written.
    """
    if title is None:
        return ['the title is empty; write `title: "Your title"`']
    if not isinstance(title, str):
        return [f"YAML reads the title as {title!r}, not as text; {QUOTE_ADVICE}"]
    title = title.strip()
    if not title:
        return ['the title is empty; write `title: "Your title"`']
    problems = []
    if raw is not None and "\n" not in title and title != raw:
        problems.append(f"YAML reads the title as {title!r}, not as written; {QUOTE_ADVICE}")
    if len(title) > TITLE_MAX_CHARS:
        problems.append(f"the title has {len(title)} characters; the limit is {TITLE_MAX_CHARS}")
    if "\n" in title:
        problems.append("write the title on one line")
    elif not _is_plain_text(title):
        problems.append("the title uses Markdown syntax; write plain words")
    if title.endswith("."):
        problems.append("remove the full stop at the end of the title")
    return problems


def body_problems(text: str) -> list[str]:
    """What is wrong with the sentence of a note. Empty when the shape is right."""
    note = text.strip()
    if not note:
        return ["the note is empty"]
    problems = []
    if len(note) > NOTE_MAX_CHARS:
        problems.append(f"the note has {len(note)} characters; the limit is {NOTE_MAX_CHARS}")
    if "\n" in note:
        problems.append("write the note as one paragraph on one line")
    elif not _is_plain_text(note):
        problems.append("the note uses Markdown syntax; write plain words")
    return problems


def group_problems(group: object) -> list[str]:
    """What is wrong with a note's group, in the words an author reads."""
    groups = _notes_format().GROUPS
    return [] if group in groups else [f"the group is {group!r}; write one of {', '.join(groups)}"]


def note_problems(text: str, *, require_title: bool = True) -> tuple[list[str], str | None, str, str | None]:
    """`(problems, title, body, group)` for a note file, the problems in the words an author reads.

    The check requires the title. `generate` passes `require_title=False`, so a note from an older
    file that was merged without the check, and so has no front matter, still ships with a null title,
    and one whose group no longer exists ships with a null group.
    """
    parsed = parse_note(text)
    problems = list(parsed.problems)
    title = group = None
    if parsed.fields is not None:
        unknown = sorted(str(key) for key in parsed.fields if key not in FRONT_MATTER_KEYS)
        if unknown:
            allowed = ", ".join(sorted(FRONT_MATTER_KEYS))
            problems.append(f"the front matter has unknown key(s) {', '.join(unknown)}; remove them (allowed: {allowed})")
        if "title" in parsed.fields:
            problems.extend(title_problems(parsed.fields["title"], parsed.raw_title))
            if isinstance(parsed.fields["title"], str):
                title = parsed.fields["title"].strip()
        elif require_title:
            problems.append("the front matter has no title; add `title: Your title`")
        if "group" in parsed.fields:
            wrong = group_problems(parsed.fields["group"])
            if require_title:
                problems.extend(wrong)
            group = None if wrong else parsed.fields["group"]
    elif require_title and not parsed.problems:
        problems.append(f"the note has no title; start the file with `{FRONT_MATTER_FENCE}`, `title: Your title`, `{FRONT_MATTER_FENCE}`")
    if not parsed.problems:
        problems.extend(body_problems(parsed.body))
    return problems, title, parsed.body, group


# --------------------------------------------------------------------------
# The pull-request check
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ChangedNote:
    """A note file that a pull request adds or changes. `text` is None when the file is not UTF-8."""

    path: str
    added: bool
    text: str | None
    shipped: bool = False  # the pull request adds it under a name that the base's history already added


def has_no_note_line(body: str) -> bool:
    return any(line.strip().casefold() == NO_NOTE_LINE for line in body.splitlines())


def check_pull_request(title: str, body: str, notes: Sequence[ChangedNote], deciding: Collection[str]) -> list[str]:
    """What stops this pull request, one sentence each. Empty when it passes."""
    # Only the check needs the title grammar, so `generate` runs from this one file in the release job.
    from check_pr_title import conventional_type

    errors = []
    for note in notes:
        if note.shipped:
            # A release deletes its notes' files, so a stale branch could bring one back and announce it again.
            errors.append(f"{note.path}: an earlier note already used this file name; choose another file name")
        if note.text is None:
            errors.append(f"{note.path}: the file is not UTF-8 text")
            continue
        errors.extend(f"{note.path}: {problem}" for problem in note_problems(note.text)[0])
    kind = conventional_type(title)
    if kind in deciding and not any(note.added for note in notes) and not has_no_note_line(body):
        errors.append(
            f"a {kind} pull request needs a user note: add a file `{NOTES_DIR}/<short-name>.md` "
            f"(see {NOTES_DIR}/README.md), or put the line `User note: none` in the pull-request body"
        )
    return errors


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def _git_bytes(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def _blob(repo: Path, revision: str, path: str) -> bytes:
    return _git_bytes(repo, "show", f"{revision}:{path}")


def _decode(data: bytes) -> str | None:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def changed_notes(repo: Path, base: str, head: str) -> list[ChangedNote]:
    """The note files that `head` adds or changes against `base`, read from `head`."""
    fields = _git(repo, "diff", "--no-renames", "--name-status", "-z", base, head, "--", NOTES_DIR).split("\0")
    changes = [
        (status, path) for status, path in zip(fields[0::2], fields[1::2], strict=False) if status in ("A", "M") and is_note_path(path)
    ]
    shipped = _ever_added(repo, base, [path for status, path in changes if status == "A"])
    return [
        ChangedNote(path, status == "A", _decode(_blob(repo, head, path)), shipped=path in shipped)
        for status, path in changes
    ]


def _ever_added(repo: Path, revision: str, paths: Sequence[str]) -> set[str]:
    """Which of `paths` some commit in `revision`'s history added: one `git log` for all of them."""
    if not paths:
        return set()
    log = _git(repo, "--literal-pathspecs", "log", "-z", "--no-renames", "--diff-filter=A", "--name-only", "--format=", revision, "--", *paths)
    return set(log.split("\0")) & set(paths)


# --------------------------------------------------------------------------
# The release notes file
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Note:
    path: str
    title: str | None
    text: str
    added_at: int
    group: str | None


def _tag_version(name: str) -> Version | None:
    """The version of a release tag: `v` and then `X.Y.Z`, the shape the notes format gives a version."""
    return _notes_format().parse_version(name[1:]) if name.startswith("v") else None


@dataclass(frozen=True)
class _Tag:
    name: str
    created: int  # the tag's creation time (the commit's for a lightweight tag)


def _earlier_groups() -> dict[str, str]:
    """The group of each note that was written before notes named one, by its file name without `.md`.

    A note whose group the list cannot tell ships with none: that is better than a release without notes.
    """
    try:
        groups = dict(json.loads(EARLIER_GROUPS.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as error:
        _warning("scripts/" + EARLIER_GROUPS.name, f"the earlier notes ship without a group: {error}")
        return {}
    gone = sorted(name for name, group in groups.items() if group_problems(group))
    if gone:
        _warning("scripts/" + EARLIER_GROUPS.name, f"these notes ship without a group, theirs does not exist: {', '.join(gone)}")
    return {name: group for name, group in groups.items() if name not in gone}


def _release_tags(repo: Path) -> dict[Version, _Tag]:
    """Each release tag by its version."""
    tags = {}
    for line in _git(repo, "for-each-ref", "--format=%(refname:strip=2) %(creatordate:unix)", "refs/tags/v*").splitlines():
        name, _, stamp = line.partition(" ")
        version = _tag_version(name)
        if version is not None:
            tags[version] = _Tag(name, int(stamp))
    return tags


def _notes_trees(repo: Path, revisions: Sequence[str]) -> list[str | None]:
    """The `user-notes` tree of each revision, or None where it has none. One git call answers them all."""
    lines = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch-check=%(objectname) %(objecttype)"],
        input="".join(f"{revision}:{NOTES_DIR}\n" for revision in revisions),
        check=True, capture_output=True, text=True, encoding="utf-8",
    ).stdout.splitlines()
    return [name if kind == "tree" else None for name, _, kind in (line.rpartition(" ") for line in lines)]


def _tree_notes(repo: Path, tree: str) -> list[tuple[str, str]]:
    """`(path, blob)` for each note file directly in the `user-notes` tree `tree`."""
    entries = []
    for entry in _git(repo, "ls-tree", "-z", tree).split("\0"):
        mode_type_blob, _, name = entry.partition("\t")
        fields = mode_type_blob.split()
        path = f"{NOTES_DIR}/{name}"
        if len(fields) == 3 and fields[1] == "blob" and is_note_path(path):
            entries.append((path, fields[2]))
    return entries


def _read_blobs(repo: Path, trees: Sequence[str], blobs: Sequence[str]) -> dict[str, bytes]:
    """The bytes of each blob, read with one `cat-file --batch`.

    The release jobs clone without file contents (`filter: blob:none`), and a released note lives only in
    older tags' trees, so git would fetch each missing blob with a round trip of its own. One fetch takes
    every blob of `trees` that the clone lacks first; a full clone lacks none and fetches nothing.
    """
    listing = _git(repo, "rev-list", "--objects", "--missing=print", *trees)
    missing = [line[1:] for line in listing.splitlines() if line.startswith("?")]
    if missing:
        subprocess.run(
            ["git", "-C", str(repo), "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
             "--recurse-submodules=no", "--filter=blob:none", "--stdin", "origin"],
            input="".join(f"{name}\n" for name in missing), check=True, capture_output=True, text=True,
        )
    output = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input="".join(f"{blob}\n" for blob in blobs).encode(), check=True, capture_output=True,
    ).stdout
    contents: dict[str, bytes] = {}
    position = 0
    for blob in blobs:
        end = output.index(b"\n", position)
        name, _, rest = output[position:end].decode().partition(" ")
        kind, _, size = rest.partition(" ")
        if kind != "blob":
            raise SystemExit(f"generate: git cannot read note blob {blob}")
        contents[name] = output[end + 1 : end + 1 + int(size)]
        position = end + 1 + int(size) + 1  # the content, then its newline
    return contents


def released_paths(repo: Path, base: str, source: str) -> list[str]:
    """The note files in `base`'s tree whose adding commit `source` contains: the notes a release cut from `source` ships.

    A release's reconciliation deletes them, after it has written them into its changelog entry.
    """
    tree = _notes_trees(repo, [base])[0]
    if tree is None:
        return []
    added = _add_commits(repo, base)
    shipped: dict[str, bool] = {}
    paths = []
    for path, _ in _tree_notes(repo, tree):
        if path not in added:
            continue
        commit = added[path][0]
        if commit not in shipped:
            ancestry = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, source], check=False)
            if ancestry.returncode not in (0, 1):
                raise SystemExit(f"released: git cannot tell whether {source} contains {commit}")
            shipped[commit] = ancestry.returncode == 0
        if shipped[commit]:
            paths.append(path)
    return sorted(paths)


def _add_commits(repo: Path, head: str) -> dict[str, tuple[str, int]]:
    """For each note path: the commit that added it and that commit's time. The newest add counts."""
    log = _git(
        repo, "-c", "core.quotepath=off", "log", "--no-renames", "--diff-filter=A", "--name-only",
        "--format=%x01%H %ct", head, "--", NOTES_DIR,
    )
    added: dict[str, tuple[str, int]] = {}
    commit: tuple[str, int] | None = None
    for line in log.splitlines():
        if line.startswith("\x01"):
            name, _, stamp = line[1:].partition(" ")
            commit = (name, int(stamp))
        elif commit is not None and is_note_path(line):
            added.setdefault(line, commit)
    return added


def _earliest_release_containing(repo: Path, commit: str) -> Version | None:
    names = _git(repo, "tag", "--list", "v*", "--contains", commit).split()
    versions = [version for name in names if (version := _tag_version(name)) is not None]
    return min(versions, default=None)


def _date(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, UTC).date().isoformat()


def generate(repo: Path, version: str, head: str = "HEAD", keep: int | None = None) -> dict:
    """The notes of the newest releases, newest first, from `repo`'s `head` (its HEAD by default) and its release tags.

    `version` is the release being built: it receives the notes that no tag contains yet. A release's
    reconciliation deletes its notes' files, so a released note is read from the release tags' trees:
    the head's tree first, then each older tag's, newest first, and a note's text comes from the newest
    tree that holds it. A note of release R always sits in R's own tree, so once the tags down to T are
    read, every release at or above T is complete; the read stops when those releases hold
    `keep` (by default `KEEP_RELEASES`) with notes, counting the version being built. The texts of a round
    of trees are read in one batch: the trees until their notes' releases could hold `keep`, and another
    round only when notes left out for their shape bring the count below it.

    Within a release the newest note comes first, so a reader that wants one note takes the first. A note
    that breaks the shape rule is left out with a warning, since it may have skipped the pull-request
    check; the build never fails for it. The result is checked by the notes format's own parser, the
    one the cell uses, before it is returned.
    """
    fmt = _notes_format()
    keep = KEEP_RELEASES if keep is None else keep
    building = fmt.parse_version(version)
    if building is None:
        raise SystemExit(f"generate: the version must read X.Y.Z, got {version!r}")
    if _git(repo, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise SystemExit("generate: this clone is shallow; fetch the full history and the tags first")
    earlier_groups = _earlier_groups()
    tags = _release_tags(repo)
    added = _add_commits(repo, head)
    older = sorted((release for release in tags if release < building), reverse=True)
    reads = [(building, head), *((release, f"refs/tags/{tags[release].name}") for release in older)]
    trees = _notes_trees(repo, [revision for _, revision in reads])
    releases: dict[Version, list[_Note]] = {}
    containing: dict[str, Version | None] = {}
    seen: set[str] = set()

    def release_of(path: str) -> Version:
        commit = added[path][0]
        if commit not in containing:
            containing[commit] = _earliest_release_containing(repo, commit)
        return containing[commit] or building

    def complete(counted: set[Version] | dict, floor: Version) -> bool:
        return sum(1 for release in counted if release >= floor) >= keep

    index = 0
    while index < len(reads):
        # A round: the trees until their notes could fill `keep` releases, then one read of their texts.
        candidates: list[tuple[str, str]] = []
        round_trees: list[str] = []
        possible = set(releases)
        floor = building
        while index < len(reads):
            (floor, _), tree = reads[index], trees[index]
            index += 1
            if tree is None:
                continue
            round_trees.append(tree)
            for path, blob in _tree_notes(repo, tree):
                if path in seen:
                    continue
                seen.add(path)
                candidates.append((path, blob))
                if path in added:
                    possible.add(release_of(path))
            if complete(possible, floor):
                break
        texts = _read_blobs(repo, round_trees, [blob for _, blob in candidates]) if candidates else {}
        for path, blob in candidates:
            text = _decode(texts[blob])
            if path not in added or text is None or not text.strip():
                _warning(path, "left out of the release notes: no readable text, or no commit that added it")
                continue
            problems, title, body, group = note_problems(text, require_title=False)
            if problems:
                _warning(path, f"left out of the release notes: {'; '.join(problems)}")
                continue
            releases.setdefault(release_of(path), []).append(
                _Note(path, title, body, added[path][1], group or earlier_groups.get(PurePosixPath(path).stem))
            )
        if complete(releases, floor):
            break
    head_time = int(_git(repo, "log", "-1", "--format=%ct", head).strip())
    newest_first = sorted(releases, reverse=True)[:keep]
    document = fmt.document(
        fmt.Release(
            fmt.version_text(release),
            release,
            _date(tags[release].created if release in tags else head_time),
            tuple(
                fmt.Note(note.title, note.text, note.group)
                for note in sorted(releases[release], key=lambda n: (-n.added_at, n.path))
            ),
        )
        for release in newest_first
    )
    try:
        fmt.parse_document(json.dumps(document))
    except ValueError as error:
        raise SystemExit(f"generate: the notes file would not pass the cell's reader: {error}") from error
    return document


def write_notes_file(output: Path, document: dict) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = output.with_name(output.name + ".tmp")
    staged.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    staged.replace(output)


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check", help="check a pull request's user note")
    check.add_argument("--repo", type=Path, default=Path("."), help="a clone that holds the pull request (read as data)")
    check.add_argument("--base", required=True, help="the revision the pull request is compared with")
    check.add_argument("--head", required=True, help="the revision that holds the pull request's files")
    check.add_argument("--title", required=True, help="the pull-request title")
    check.add_argument("--body", default="", help="the pull-request body")

    build = commands.add_parser("generate", help="write the release notes file")
    build.add_argument("--repo", type=Path, default=Path("."), help="a full clone with the version tags")
    build.add_argument("--version", required=True, help="the version being built, as X.Y.Z")
    build.add_argument("--output", type=Path, required=True, help="where to write the notes file")

    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            errors = check_pull_request(
                args.title, args.body, changed_notes(args.repo, args.base, args.head), deciding_types()
            )
            if errors:
                print("User note check failed:", file=sys.stderr)
                for error in errors:
                    # A file name may hold a line break; one error stays one line of the log.
                    print("  - " + error.replace("\n", " ").replace("\r", " "), file=sys.stderr)
                return 1
            print("User note check passed.")
            return 0
        document = generate(args.repo, args.version)
        write_notes_file(args.output, document)
        print(f"Wrote {len(document['releases'])} release(s) with notes to {args.output}")
        return 0
    except subprocess.CalledProcessError as error:
        detail = error.stderr if isinstance(error.stderr, str) else (error.stderr or b"").decode("utf-8", "replace")
        print(f"git failed: {' '.join(map(str, error.cmd))}\n{detail}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

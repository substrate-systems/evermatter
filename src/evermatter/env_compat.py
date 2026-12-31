"""Alternate setting prefixes (EXOMEM_*, KB_MCP_*) onto EVERMATTER_*.

Internal code reads only `EVERMATTER_*`. A deployment may name a setting with the
pre-rename prefix `EXOMEM_*` or the older `KB_MCP_*` instead. Every
source of settings (the process environment, a `.env` file, a service
environment file) renames its own alias names into `EVERMATTER_*` before its own
precedence rules apply, and the renamed source no longer holds the alias names.
So a source never lets an alias beat an explicit `EVERMATTER_X`, a value that code
writes later wins, a child process inherits one name, and a conflict between two
sources is seen under one name.

Renaming the process environment removes the alias names from it, `KB_MCP_*`
included: a process that read `KB_MCP_X` before the package imported finds it
gone afterwards and reads `EVERMATTER_X`. A child process never sees a `KB_MCP_*` name.

A writer persists `EVERMATTER_X` only (`emitted_name`), and removes the other spellings
of a setting it rewrites (`names_for`), so no file holds one setting under two names.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import NamedTuple, TypeVar

log = logging.getLogger(__name__)

V = TypeVar("V")

LEGACY_PREFIX = "KB_MCP_"
# The prefix every setting carried until the package became `evermatter`.
PREVIOUS_PREFIX = "EXOMEM_"
CANONICAL_PREFIX = "EVERMATTER_"
# Closed by the product's naming history, in precedence order after EVERMATTER_; the hooks copy this rule.
ALIAS_PREFIXES = (PREVIOUS_PREFIX, LEGACY_PREFIX)
SETTING_PREFIXES = (CANONICAL_PREFIX, *ALIAS_PREFIXES)
# The import names the package has had: `python -m <name>.<module>` starts the same code under each.
# nosemgrep: ep-word-set -- closed by the product's naming history, not a customer's vocabulary
IMPORT_NAMES = ("evermatter", "exomem", "kb_mcp")
# Placement settings select where data lives, so a guess acts on the wrong vault or state root.
# Closed set of setting names (without prefix) that this code itself defines, never a customer's.
# nosemgrep: ep-word-set -- the closed set is stated in the comment above
PLACEMENT_SETTINGS = frozenset({"VAULT_PATH", "STATE_ROOT", "HOSTED_STATE_ROOT"})

#: The setting that asks for the `.env` of one folder; `folder_settings` reads it from the process environment alone.
FOLDER_SETTING = "EVERMATTER_FOLDER_ENV"

#: The names that a comparison of a file's paths takes from the environment: the user's own folders.
# nosemgrep: ep-word-set -- closed by the operating systems' own variables, not a customer's vocabulary
_HOME_NAMES = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA")


class Conflict(NamedTuple):
    """One source sets `alias` (an EXOMEM_ name) and `canonical` to different values."""

    alias: str
    canonical: str


_advised = False
# The process environment's conflicts, kept because promotion removes the alias
# that held one side: the entry point refuses a placement conflict from here.
_process_conflicts: list[Conflict] = []
# The process environment as the process inherited it, kept because the first rename removes
# its alias names. The supervisor reads its environment files over this copy, by literal name.
_inherited: dict[str, str] | None = None
# A conflict is warned about once per process: the same environment is mapped again
# by every later loader, and one line per pair is enough for the operator.
_reported: set[Conflict] = set()


class SettingsConflict(ValueError):
    """A source sets a pre-rename name and its EVERMATTER_ name to different values.

    The message names the variables, never their values: they may be secrets.
    """

    def __init__(
        self,
        conflicts: Iterable[Conflict],
        source: str,
        remedy: str = (
            "Set each value once, under its EVERMATTER_ name, and remove or unset the other "
            "name, then run it again."
        ),
    ) -> None:
        self.conflicts = tuple(conflicts)
        self.source = source
        pairs = "; ".join(f"{c.alias} and {c.canonical}" for c in self.conflicts)
        super().__init__(
            f"{pairs} are set to different values in {source}, so it is unclear which to use. {remedy}"
        )


# The flags a command line uses to identify itself without acting. argparse and the CLI define
# them, so the set is closed; a refusal that would block them only hides the conflict message.
# nosemgrep: ep-word-set -- the three flags are fixed by argparse and the CLI, not by data
IDENTIFICATION_FLAGS = frozenset({"--version", "--help", "-h"})


def asks_only_to_identify(args: Iterable[str]) -> bool:
    """Whether a command line asks only for the version or help, which acts on no setting."""
    return any(arg in IDENTIFICATION_FLAGS for arg in args)


def is_placement(conflict: Conflict) -> bool:
    return conflict.canonical[len(CANONICAL_PREFIX) :] in PLACEMENT_SETTINGS


def rename_settings(settings: Mapping[str, V]) -> tuple[dict[str, V], list[Conflict]]:
    """`settings` with each alias name renamed into its `EVERMATTER_X` name, and the alias names removed.

    An `EVERMATTER_X` that `settings` sets is never replaced. When it is unset,
    `EXOMEM_X` then `KB_MCP_X` fills it. A value of None counts as unset. The
    conflicts name each `EXOMEM_X` whose value differs from a set `EVERMATTER_X`;
    a differing `KB_MCP_X` loses to `EVERMATTER_X` silently.
    """
    renamed: dict[str, V] = {}
    aliases: dict[str, dict[str, V]] = {}
    for name, value in settings.items():
        prefix = next((p for p in ALIAS_PREFIXES if name.startswith(p)), None)
        if prefix is None:
            renamed[name] = value
        elif value is not None:
            aliases.setdefault(CANONICAL_PREFIX + name[len(prefix) :], {})[prefix] = value
    conflicts: list[Conflict] = []
    for canonical, by_prefix in aliases.items():
        explicit = renamed.get(canonical)
        if explicit is None:
            renamed[canonical] = next(by_prefix[p] for p in ALIAS_PREFIXES if p in by_prefix)
        elif PREVIOUS_PREFIX in by_prefix and by_prefix[PREVIOUS_PREFIX] != explicit:
            conflicts.append(
                Conflict(PREVIOUS_PREFIX + canonical[len(CANONICAL_PREFIX) :], canonical)
            )
    return renamed, conflicts


def _setting_suffix(name: str) -> str | None:
    """`name` without its setting prefix, or None when `name` is not a setting."""
    return next((name[len(p) :] for p in SETTING_PREFIXES if name.startswith(p)), None)


def names_for(name: str) -> tuple[str, ...]:
    """Every name that can set `name`, highest precedence first.

    A setting named under any of the three prefixes has the other two names too; any
    other name stands alone. A writer that rewrites or removes a setting handles all of
    them, or an alias line would bring the old value back.
    """
    suffix = _setting_suffix(name)
    if suffix is None:
        return (name,)
    return tuple(prefix + suffix for prefix in SETTING_PREFIXES)


def emitted_name(name: str) -> str:
    """The name a writer persists for `name`: `EVERMATTER_X` for a setting, else `name` itself.

    Code reads `EVERMATTER_X`, so a writer that holds an internal name maps it here before it
    writes a file, a client configuration or an image. A command that a script starts
    from its own environment is not persisted and still takes `EVERMATTER_X`.
    """
    suffix = _setting_suffix(name)
    return name if suffix is None else CANONICAL_PREFIX + suffix


def settle_conflicts(
    conflicts: Iterable[Conflict], *, source: str, refuse_all: bool = False
) -> None:
    """Refuse a placement conflict (every conflict with `refuse_all`); warn once about the rest.

    Refusal costs one stopped run and the fix is to delete one line; a guess acts on the wrong vault,
    state root or credential store. `EVERMATTER_X` wins every warned conflict.
    """
    conflicts = list(conflicts)
    refused = [c for c in conflicts if refuse_all or is_placement(c)]
    if refused:
        raise SettingsConflict(refused, source)
    for conflict in conflicts:
        _warn(conflict)


def _warn(conflict: Conflict) -> None:
    if conflict in _reported:
        return
    _reported.add(conflict)
    log.warning(
        "%s and %s are both set to different values; using %s. Set the value once, "
        "under %s, and remove or unset %s.",
        conflict.alias,
        conflict.canonical,
        conflict.canonical,
        conflict.canonical,
        conflict.alias,
    )


def canonical_settings(
    settings: Mapping[str, V], *, source: str, refuse_all: bool = False
) -> dict[str, V]:
    """`rename_settings`, with its conflicts settled for the source named `source`."""
    renamed, conflicts = rename_settings(settings)
    settle_conflicts(conflicts, source=source, refuse_all=refuse_all)
    return renamed


def inherited_environment() -> dict[str, str]:
    """A copy of the process environment as it was before the first rename removed its alias names."""
    return dict(os.environ if _inherited is None else _inherited)


def promote_legacy() -> list[str]:
    """Rename the alias names in the process environment into `EVERMATTER_X`, and remove them.

    Returns the canonical names that were populated from an alias this call. Safe
    to call repeatedly: the first call removes the aliases, so a later write of
    `EVERMATTER_X` wins and a child process inherits one name. Call again after any
    late environment loading. A conflict cannot raise here, because this runs at
    package import; it is recorded for `refuse_process_conflicts` and warned
    about once. Logs one advisory line, once per process, the first time a
    `KB_MCP_*` name is found.
    """
    global _advised, _inherited
    before = dict(os.environ)
    if _inherited is None:
        _inherited = dict(before)
    renamed, conflicts = rename_settings(before)
    removed = [name for name in before if name not in renamed]
    for name in removed:
        os.environ.pop(name, None)
    promoted = [name for name in renamed if name not in before]
    for name in promoted:
        os.environ[name] = renamed[name]
    for conflict in conflicts:
        if conflict not in _process_conflicts:
            _process_conflicts.append(conflict)
        _warn(conflict)
    if not _advised and any(name.startswith(LEGACY_PREFIX) for name in removed):
        _advised = True
        log.info(
            "legacy KB_MCP_* environment variables detected and honored; "
            "prefer the EVERMATTER_* names going forward",
        )
    return promoted


def refuse_process_conflicts(*, every_setting: bool = False) -> None:
    """Raise `SettingsConflict` for a conflict that the process environment held at promotion.

    Only a placement conflict by default; a command that writes a credential passes `every_setting`.
    """
    refused = [c for c in _process_conflicts if every_setting or is_placement(c)]
    if refused:
        raise SettingsConflict(refused, "the process environment")


def is_module_command(words: Sequence[str], module: str, *following: str) -> bool:
    """Whether `words` begin `-m <module> <following...>`, with `module` under any import name the package has had.

    A reader of an installed unit or a running process accepts every name: a unit that an earlier
    release wrote says `exomem`, and keeps working through the alias package.
    """
    _, dot, rest = module.partition(".")
    return (
        len(words) >= 2 + len(following)
        and words[0] == "-m"
        and words[1] in [name + dot + rest for name in IMPORT_NAMES]
        and list(words[2 : 2 + len(following)]) == list(following)
    )


def program_module(argv: Sequence[str]) -> tuple[str, list[str]] | None:
    """The module and its arguments when `argv` is `python [options] -m module [args]`, else None.

    This is the interpreter's own option grammar: `-m` ends the options, and it may join other
    flags (`-Im`) or its module (`-mevermatter.x`). `-W` and `-X` take a value; `-c` runs code, not a module.
    """
    index = 1
    while index < len(argv):
        arg = argv[index]
        if arg == "--check-hash-based-pycs":
            index += 2
            continue
        if not arg.startswith("-") or arg in ("-", "--"):
            return None  # a script, standard input or the end of the options
        flags = "" if arg.startswith("--") else arg[1:]
        for position, flag in enumerate(flags, start=1):
            joined = arg[position + 1 :]
            if flag == "m":
                module = joined or (argv[index + 1] if index + 1 < len(argv) else "")
                return (module, list(argv[index + (1 if joined else 2) :])) if module else None
            if flag == "c":
                return None
            if flag in "WX":  # takes a value: the rest of this argument, or the next one
                index += 0 if joined else 1
                break
        index += 1
    return None


def refuse_program_entry_conflicts(orig_argv: Sequence[str] | None = None) -> None:
    """Exit with code 2 when `python -m evermatter.<module>` starts on a placement conflict.

    The managed supervisor, the lease coordinator, the upgrade and import jobs and the media
    children are run as modules, so none passes through the CLI's own refusal. They share one
    check at package import, which cannot raise for a library user: it acts only when the
    interpreter was started with `-m evermatter.<module>`, or the same module under an older import
    name (`exomem`, `kb_mcp`), which installed service units still use. `-m evermatter` refuses in
    its own `main`, and a version or help request runs.
    """
    program = program_module(sys.orig_argv if orig_argv is None else orig_argv)
    if program is None:
        return
    module, arguments = program
    package, _, name = module.partition(".")
    if package not in IMPORT_NAMES or name in ("", "__main__"):
        return
    if asks_only_to_identify(arguments):
        return
    try:
        refuse_process_conflicts()
    except SettingsConflict as conflict:
        print(f"{module}: not run. {conflict}", file=sys.stderr)
        raise SystemExit(2) from conflict


def refuse_placement_conflicts_across(sources: Iterable[Mapping[str, str]], *, source: str) -> None:
    """Treat `sources` that one process reads together as one source for placement conflicts.

    Each source holds its names as written, before any rename. A later source's value for a
    name replaces an earlier one's by that literal spelling, as an environment file replaces
    what its supervisor inherited, so an edit under either spelling takes effect alike. The
    merged view then refuses an `EXOMEM_X` that disagrees with the `EVERMATTER_X` in force:
    a conflict between the supervisor and a file, or between two files, would otherwise give
    two processes of one service two places. Each source's own conflicts are settled by
    `canonical_settings`.
    """
    merged: dict[str, str] = {}
    for settings in sources:
        merged.update(settings)
    _, conflicts = rename_settings(merged)
    refused = [c for c in conflicts if is_placement(c)]
    if refused:
        # Each pair is set under one name in the supervisor's own environment, taken when the unit
        # started, and under the other in a file, so deleting a line from the file may not settle it.
        raise SettingsConflict(
            refused,
            source,
            remedy=(
                "Each pair is set under one name in the supervisor's own environment, taken "
                "when the unit started, and under the other in a service environment file. "
                "Restart the unit so that it takes the file's names, or change the file so "
                "that its value matches."
            ),
        )


def compared_settings(dotenv_path: str | os.PathLike[str]) -> dict[str, str | None]:
    """The values a `.env` file sets, under the names it uses, to compare and never to apply.

    A `${NAME}` takes its value from the lines above it, or from `_HOME_NAMES`. A line that needs any other name of
    the environment has the value None: the file does not count, or that is not decided yet.
    """
    from dotenv.main import DotEnv
    from dotenv.variables import Variable, parse_variables

    values: dict[str, str | None] = {}
    known = {name: value for name in _HOME_NAMES if (value := os.environ.get(name))}
    for name, value in DotEnv(dotenv_path, interpolate=False, encoding="utf-8").parse():
        parts = list(parse_variables(value or ""))
        if any(isinstance(part, Variable) and part.name not in known
               and (part.default is None or part.name in os.environ) for part in parts):
            values[name] = None
            known.pop(name, None)
        else:
            values[name] = known[name] = "".join(part.resolve(known) for part in parts)
    return values


def settings_in(text: str, *also: str) -> dict[str, str | None]:
    """The settings of this product, of fastmcp and of its GitHub sign-in that `.env` text holds, and those that `also`
    names, under upper-case names: Windows knows a name in any case. python-dotenv reads the text, as it does for the
    server that loads it, and a `${NAME}` stays as written."""
    from io import StringIO

    from dotenv.main import DotEnv

    ours = (*SETTING_PREFIXES, "FASTMCP_", "GITHUB_CLIENT_")
    bindings = DotEnv(None, stream=StringIO(text), interpolate=False).parse()
    return {name.upper(): value for name, value in bindings if name.upper().startswith(ours) or name.upper() in also}


def expanded_in(text: str) -> dict[str, str | None]:
    """Every name that `.env` text sets, with the value that python-dotenv expands from the lines above it, to compare
    and never to apply. A `${NAME}` that no line above sets stays as a mark: the environment here is not the server's."""
    from io import StringIO

    from dotenv.main import DotEnv
    from dotenv.variables import Variable, parse_variables

    values: dict[str, str | None] = {}
    for name, value in DotEnv(None, stream=StringIO(text), interpolate=False).parse():
        values[name] = None if value is None else "".join(
            repr(part) if isinstance(part, Variable) and part.name not in values else part.resolve(values)
            for part in parse_variables(value))
    return values


def read_lines(text: str) -> list[tuple[str, int]]:
    """Each name that python-dotenv reads from `.env` text, with its line. A line that it drops, as it drops one with a
    broken quote and often the next, is not there."""
    import re
    from io import StringIO

    from dotenv.parser import parse_stream

    lines: list[tuple[str, int]] = []
    for binding in parse_stream(StringIO(text)):
        if binding.key is not None:
            blank = re.match(r"\s*", binding.original.string).group()
            lines.append((binding.key, binding.original.line + len(re.findall(r"\r\n|\n|\r", blank))))
    return lines


def setting_lines(text: str) -> dict[str, int]:
    """The line of `.env` text on which each name is last set, for a message that must not print the name: where the
    quotes are broken, a name can be a piece of a secret."""
    return dict(read_lines(text))


def service_file_settings(text: str) -> dict[str, str]:
    """The `KEY=value` assignments of a service's environment file, as the managed service gives them to its worker.

    Unlike python-dotenv it expands no `${NAME}`, takes no `export` line and keeps a note after a value.
    """
    values: dict[str, str] = {}
    for line in text.splitlines():
        entry = line.strip()
        if not entry or entry.startswith("#") or "=" not in entry:
            continue
        name, _, value = entry.partition("=")
        name = name.strip()
        if not name or not (name[0].isalpha() or name[0] == "_"):
            continue
        if not all(character.isalnum() or character == "_" for character in name):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        values[name] = value
    return values


def dotenv_settings(
    dotenv_path: str | os.PathLike[str] | None = None,
) -> tuple[dict[str, str], list[Conflict]]:
    """The values a `.env` file sets, renamed into `EVERMATTER_X`, with the file's own conflicts.

    The caller passes a trusted path: one that `dotenv_guard` checked, or the installer's `service.env`, which
    `agenda_session` reads. Two names have no effect in any `.env`: `EVERMATTER_FOLDER_ENV`, which only the process
    environment may set, and `FASTMCP_ENV_FILE`, which would send fastmcp to a file that no guard has checked.
    """
    import dotenv

    renamed, conflicts = rename_settings(dotenv.dotenv_values(dotenv_path))
    return {
        name: value for name, value in renamed.items()
        # On Windows the environment knows a name in any case.
        if value is not None and emitted_name(name.upper()) not in (FOLDER_SETTING, "FASTMCP_ENV_FILE")
    }, conflicts


@contextmanager
def no_dotenv_autoload() -> Iterator[None]:
    """Keep a library from loading a `.env` that it looks for by itself while it is imported.

    `magika`, which markitdown imports, loads one from its own checkout. python-dotenv does nothing under this name.
    """
    name = "PYTHON_DOTENV_DISABLED"
    before = os.environ.get(name)
    os.environ[name] = "1"
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = before


def is_fastmcp_setting(name: str) -> bool:
    """Whether fastmcp reads this setting, in any case: its `home` holds the local session store."""
    return name.upper().startswith("FASTMCP_")


def apply_settings(settings: Mapping[str, str], *, override: bool) -> bool:
    """Write `settings` into the process environment; without `override`, an exported name stays."""
    applied = False
    for name, value in settings.items():
        if override or name not in os.environ:
            os.environ[name] = value
            applied = True
    return applied


def load_dotenv(
    dotenv_path: str | os.PathLike[str] | None = None, *, override: bool = False, use_placement: bool = True,
    use_fastmcp: bool = True,
) -> bool:
    """Load a `.env` file after renaming its alias names, so only `EVERMATTER_X` reaches the environment.

    A file that sets only `EXOMEM_X` gives the process `EVERMATTER_X`. Under
    `override` it beats an exported `EVERMATTER_X`, exactly as the file's own
    `EVERMATTER_X` would; without it, an exported value stays. A placement conflict
    inside the file raises `SettingsConflict`. A managed worker already has
    its placement from the supervisor, so it only applies other settings here.
    A command, unlike a server, leaves out fastmcp's own settings.
    """
    settings, conflicts = dotenv_settings(dotenv_path)
    if not use_fastmcp:
        settings = {name: value for name, value in settings.items() if not is_fastmcp_setting(name)}
    if not use_placement:
        settings = {name: value for name, value in settings.items()
                    if not name.startswith(CANONICAL_PREFIX) or name[len(CANONICAL_PREFIX):] not in PLACEMENT_SETTINGS}
        conflicts = [conflict for conflict in conflicts if not is_placement(conflict)]
    settle_conflicts(conflicts, source="the .env file")
    return apply_settings(settings, override=override)

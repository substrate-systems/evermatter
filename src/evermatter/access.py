"""Access tiers — what the skill may DO to a path, decoupled from WHERE it lives.

A path resolves to exactly one tier:

- ``excluded``    — invisible to find/embedding AND unwritable (truly private).
- ``readonly``    — findable, but every write is refused (no override). The
                    "off-limits" marker: lets a curated-thinking folder be
                    folded into the managed root and stay write-protected
                    without moving it back out of the search corpus.
- ``append-only`` — ``Sources/`` and ``Evidence/`` (add/preserve only).
- ``read-write``  — the default (Notes/, compiled material, data subtrees).

Tiers come from a live-loaded ``<managed root>/_access.yaml`` (folder paths, one
subtree per entry) layered over built-in defaults. The config is read fresh when
its mtime changes — edit it desk-side and the next call sees the new policy, no
restart (mirrors ``project-keys.yaml``). Decoupling *capability* from *location*
is the same move as decoupling *searchability* from a folder: a single
the managed root boundary, with per-subtree access governed by this file.

This layer is ADDITIVE and back-compatible: with no ``_access.yaml`` present,
only ``Sources/``/``Evidence/`` differ from ``read-write`` — the existing
curated-tree write guard (``vault.in_curated_tree`` + ``allow_curated``) is
untouched. The migration that folds the curated trees into the KB seeds
``_access.yaml`` with them as ``readonly``.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import posixpath
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from . import kbdir, state_paths, unicode_forms
from .kbdir import Layout, managed_root, managed_root_rel, managed_split, managed_split_parts

log = logging.getLogger(__name__)

TIER_EXCLUDED = "excluded"
TIER_READONLY = "readonly"
TIER_APPEND_ONLY = "append-only"
TIER_READ_WRITE = "read-write"


@functools.cache
def append_only_areas() -> frozenset[str]:
    """The append-only KB subtrees: the areas of the shipped raw (source and evidence) note types.

    Kept here (not just vault.py) so access_tier is the single source of truth for the tier of a
    path. A raw type's area sits at the managed root in every layout.
    """
    # layout imports modules that import access, so the registry waits for the first call.
    from . import layout, note_types

    areas = (
        # A raw type's area does not depend on the layout, so no vault is read for it.
        layout.area_folder(note_type, layout.Layout.NESTED)
        for note_type in note_types.shipped(note_types.raw)
    )
    return frozenset(area for area in areas if area is not None)


_PolicySignature = tuple[int, int, int, int, int]
_PolicyState = tuple[str, dict[str, list[str]], bool]


@dataclass(frozen=True, slots=True)
class _Rules:
    """The rules in force for one access file, and the stat of the bytes that gave them.

    `source` is the digest of those bytes, so that they decide the same way each time this process reads them.
    `fault` is what the owner must know when the bytes do not decide alone. `known` is False when no byte of the file
    could be read as a rule and no earlier rules were kept, so nothing may fall back on this. `beside` is the stat of the
    kept copy that rules beside a fault were joined with, so that they are joined again once another process moves it.
    """

    signature: _PolicySignature | str
    fingerprint: str
    tiers: dict[str, list[str]]
    source: str = ""
    fault: str | None = None
    known: bool = True
    beside: _PolicySignature | None = None


# The rules in force per config-file path. Find refreshes the byte fingerprint
# once before its hot-cache lookup; page-level access checks then reuse this
# parsed snapshot without rereading the policy.
# ONLY bytes that were read are ever stored here: caching a degraded read would
# install a policy more permissive than the real one under an unchanged stat
# signature, which is a cached fail-open on a privacy boundary.
_CACHE: dict[str, _Rules] = {}
#: Per config-file path, what the owner must know while the file cannot be opened.
_UNOPENED: dict[str, str] = {}
#: The signature of rules that an earlier process kept, so no stat of the file ever equals it.
_KEPT: _PolicySignature = (-1, -1, -1, -1, -1)
#: The rules in force, in the vault's private state folder: a restart beside a broken file still has them.
KEPT_RULES_FILENAME = ".access-rules.json"
_BOUND_ACCESS_POLICY: ContextVar[tuple[Path, _PolicyState] | None] = ContextVar("exomem_bounded_access_policy", default=None)
PUBLICATION_POLICY_MAX_BYTES = 64 * 1024

# Identity reported while the policy file exists but has never been read
# successfully in this process. Deliberately stable rather than per-error-type:
# a retry storm must not churn recall identity.
UNAVAILABLE_POLICY_FINGERPRINT = "unavailable"
# Identity of a genuinely absent policy file — a real state, not an error.
MISSING_POLICY_FINGERPRINT = "missing"


@dataclass(frozen=True, slots=True)
class PublicationPolicySnapshot:
    """One bounded exact access-policy identity for derived publication."""

    fingerprint: str


@dataclass(frozen=True, slots=True)
class Reading:
    """What the bytes of `_access.yaml` declare: every entry that can be read, and the first fault, if any.

    The fault is text for the owner. It names a line and quotes nothing. `whole` says that the tiers hold every entry,
    so that an unknown key is the only fault. `parsed` is False when the bytes are no YAML text at all.
    """

    tiers: dict[str, list[str]]
    fault: str | None = None
    whole: bool = True
    parsed: bool = True


#: The access file's name at the managed root, for the code that must tell a user's file from the policy file.
ACCESS_FILENAME = "_access.yaml"


def access_config_path(vault_root: Path) -> Path:
    return managed_root(vault_root) / ACCESS_FILENAME


def holds_access_rules(vault_root: Path, rel_path: str) -> bool:
    """Whether `rel_path` reaches the place of the access file: the file, any other name of it, or a path through it.

    While the file is there, the disk says whether both are one file, whatever they are called. An empty place has
    nothing to compare, and a file or a folder in it would set rules or close every page, so `_leads_to` asks for
    the folder and the name. When the file is a link, it asks the same about the place that the link leads to.

    A page that the store serves is not looked for on the disk, since a request reads such a page from the store alone.
    """
    from .vault_store import read as store_read  # It imports modules that import this one.

    root, rules = Path(vault_root), access_config_path(vault_root)
    if _leads_to(root, rel_path, rules):
        return True
    if not store_read.serves(root, rel_path):
        try:
            if (root / rel_path).samefile(rules):
                return True
        except (OSError, ValueError):  # One of the two is not there.
            pass
    if not rules.is_symlink():
        return False
    try:
        return _leads_to(root.resolve(), rel_path, rules.resolve())
    except (OSError, RuntimeError, ValueError):  # The link leads to itself or to another drive.
        return False


def _leads_to(root: Path, rel_path: str, file: Path) -> bool:
    """Whether a step of `rel_path` has the folder of `file` and a name that some disk could open as its name.

    Every step counts, also one that `..` leaves again: a writer that makes each folder on its way makes that one.
    """
    steps = rel_path.replace("\\", "/").split("/")
    name = _letters(file.name)
    return any(
        _letters(step) == name and _is_folder(root, "/".join(steps[:at]), file.parent)
        for at, step in enumerate(steps)
    )


def _letters(name: str) -> str:
    """The ASCII letters and digits of `name`, without its case and without a Windows stream behind a colon.

    Disks fold or ignore many other characters, and no two disks the same ones, so none of them counts.
    """
    folded = unicode_forms.normalize("NFKD", name).casefold().split(":", 1)[0]
    return "".join(char for char in folded if char.isascii() and char.isalnum())


def _is_folder(root: Path, rel_path: str, folder: Path) -> bool:
    """Whether `rel_path` is `folder`, for the disk or as another disk could read its text."""
    try:
        if (root / rel_path).samefile(folder):
            return True
    except (OSError, ValueError):
        pass
    asked, wanted = posixpath.normpath(rel_path), os.path.relpath(folder, root).replace(os.sep, "/")
    return [_letters(part) for part in asked.split("/")] == [_letters(part) for part in wanted.split("/")]


def _load_config(vault_root: Path) -> dict[str, list[str]]:
    """Read ``_access.yaml`` → ``{"readonly": [...], "excluded": [...]}``.

    Missing → empty policy. Never raises: a broken config must not take down
    search. Live-reloaded on content change. A file that cannot be read or
    understood retains the rules in force instead of widening, and
    :func:`unread_rules` tells the owner; callers that
    ENFORCE tiers must go through :func:`access_tier`, which additionally
    honors the fail-closed state this function cannot express.
    """
    return _policy_state(vault_root)[1]


def policy_fingerprint(vault_root: Path) -> str:
    """Return current access-policy byte identity and refresh its parsed cache.

    This is intentionally content-based rather than mtime-based: access policy
    changes are security boundaries and must invalidate find's hot result cache
    even after a same-size or timestamp-preserving replacement. In a `root` vault
    the identity also follows the registered areas that read the tiers' paths, so a
    registry save that adds an area moves it while the bytes stay as they were.

    A transient stat/read failure deliberately reports the LAST GOOD identity.
    Moving it would flip ``recall_policy.recall_policy_identity``, which makes
    ``live_recall_checkpoint`` fail closed and drives ``recall_checkpoint``
    into its O(corpus) reprojection branch — advancing the recall generation
    with zero writes and refusing semantic admission until the next
    republication.
    """
    return _policy_state(vault_root)[0]


def publication_policy_snapshot(vault_root: Path) -> PublicationPolicySnapshot | None:
    """Safely snapshot exact policy bytes for a derived publication.

    Unreadable, replaced, or over-limit bytes fail closed; an absent policy has
    the stable explicit ``missing`` identity.
    """
    evidence = _publication_policy_evidence(vault_root)
    return None if evidence is None else evidence[0]


def publication_policy_exclusions(vault_root: Path) -> tuple[str, bool] | None:
    """Decide exclusions from the same bounded bytes that supply the fingerprint."""
    state = bounded_policy_state(vault_root)
    return None if state is None else (state[0], bool(state[1]["excluded"]))


def bounded_policy_state(vault_root: Path) -> _PolicyState | None:
    """Return verified access policy at the publication byte allowance."""
    evidence = _publication_policy_evidence(vault_root)
    if evidence is None or evidence[1] is None:
        return None
    return evidence[0].fingerprint, evidence[1], False


@contextmanager
def bind_bounded_policy(vault_root: Path, state: _PolicyState) -> Iterator[None]:
    """Reuse verified bounded access bytes during one Records snapshot."""
    token = _BOUND_ACCESS_POLICY.set((vault_root, state))
    try:
        yield
    finally:
        _BOUND_ACCESS_POLICY.reset(token)


def unbounded_policy_state(vault_root: Path) -> _PolicyState:
    """The Access state that `access_tier` reads, from the file whatever its size and outside any bound state.

    A snapshot read whose Access rules the bounded check cannot prove decides under it, as the store
    thread would (design D4): a file that is not understood leaves the rules in force, and a failed read the degraded state.
    """
    token = _BOUND_ACCESS_POLICY.set(None)
    try:
        return _policy_state(vault_root)
    finally:
        _BOUND_ACCESS_POLICY.reset(token)


@contextmanager
def held_policy(vault_root: Path) -> Iterator[Callable[[], bool]]:
    """Read the Access state once for a build that asks for the tier of every page.

    The yielded function says, at the end of the build, whether the rules in force moved meanwhile: the build then
    judged by rules that no longer hold and starts again. It reads the state as each page's read would, so it also sees
    a folder that another process keeps closed beside a fault, which moves no stat of the file. A file that cannot be
    opened is not held: each page asks again, because no stat says when it opens.
    """
    state = _policy_state(vault_root)
    if state[2] or str(access_config_path(vault_root)) in _UNOPENED:
        yield lambda: False
        return
    with bind_bounded_policy(vault_root, state):
        yield lambda: unbounded_policy_state(vault_root) != state


def policy_file_stamp(vault_root: Path) -> _PolicySignature | str:
    """The stat of `_access.yaml`, following links, for a recheck at fixed cost. Absence and a failed stat
    are values of their own."""
    try:
        return _policy_signature(access_config_path(vault_root))
    except FileNotFoundError:
        return MISSING_POLICY_FINGERPRINT
    except OSError as error:
        return f"unreadable:{error.errno}"


def _publication_policy_evidence(
    vault_root: Path,
) -> tuple[PublicationPolicySnapshot, dict[str, list[str]] | None] | None:
    """The identity and tiers of the bytes on disk; no tiers when nothing in them reads and no rules are kept."""
    root = Path(vault_root)
    path = access_config_path(root)
    try:
        path.lstat()
    except FileNotFoundError:
        return PublicationPolicySnapshot(MISSING_POLICY_FINGERPRINT), _empty_policy()
    except OSError:
        return None
    try:
        from . import vault

        signature = _policy_signature(path)
        raw, _guard = vault.read_bounded_guarded_bytes(
            root,
            path.relative_to(root).as_posix(),
            limit=PUBLICATION_POLICY_MAX_BYTES,
        )
    except (OSError, ValueError):
        return None
    # The same identity as `policy_fingerprint`: a recall checkpoint is published only while the two agree.
    rules = _decided(root, str(path), raw, signature)
    return PublicationPolicySnapshot(_bound_to_areas(rules)), rules.tiers if rules.known else None


def _policy_signature(path: Path) -> _PolicySignature:
    stat = path.stat()
    return (
        stat.st_mtime_ns,
        stat.st_ctime_ns,
        stat.st_size,
        stat.st_dev,
        stat.st_ino,
    )


def _bound_to_areas(rules: _Rules) -> str:
    """The identity of exact policy bytes, bound to the areas that read its tiers in a `root` vault.

    An earlier release read an entry below `Notes/` there at one place alone, and a page in the folder that a relayout
    moved the vault out of as the registries said, so its indexes do not count as current.
    """
    # layout imports modules that import access, so it waits for the first call.
    from . import layout

    bound = layout.fold_selector_identity(rules.fingerprint)
    former = kbdir.bound().former if any(rules.tiers.values()) else ""
    if not former and all(
        layout.tier_selectors(tuple(tier)) == layout.read_selectors(tuple(tier)) for tier in rules.tiers.values()
    ):
        return bound
    return hashlib.sha256(f"{bound}\0every place\0{former}".encode()).hexdigest()


def _empty_policy() -> dict[str, list[str]]:
    return {"readonly": [], "excluded": []}


def _in_force(vault_root: Path, key: str) -> list[_Rules]:
    """The rules in force before this read: those that a process of this vault kept last, then this process's own.

    Another process may have read a file that this one missed, so both count.
    """
    cached = _CACHE.get(key)
    return [rules for rules in (_kept(vault_root), cached) if rules is not None and rules.known]


def _joined(earlier: list[_Rules], raw: bytes, read: dict[str, list[str]]) -> tuple[str, dict[str, list[str]]]:
    """The identity and the tiers that close what `earlier` rules or the entries just `read` close.

    When no rule moved they are those of the earlier rules, the kept ones first, so that processes with the same rules
    give them one identity.
    """
    closed = {name: {entry for part in (*(rules.tiers for rules in earlier), read) for entry in part[name]} for name in read}
    for rules in earlier:
        if all(set(rules.tiers[name]) == closed[name] for name in closed):
            return rules.fingerprint, rules.tiers
    tiers = {name: sorted(entries) for name, entries in closed.items()}
    return _identity(raw, tiers), tiers


def kept_stamp(vault_root: Path) -> _PolicySignature | None:
    """The stat of the copy that `_kept` reads, or None when there is none."""
    from . import state_paths

    try:
        return _policy_signature(state_paths.vault_state_dir(vault_root) / KEPT_RULES_FILENAME)
    except (OSError, ValueError):
        return None


def rests_on_kept_rules(vault_root: Path) -> bool:
    """Whether the last read of the file joined the copy: the file has a fault or cannot be opened."""
    key = str(access_config_path(vault_root))
    rules = _CACHE.get(key)
    return key in _UNOPENED or (rules is not None and rules.fault is not None)


def _kept(vault_root: Path) -> _Rules | None:
    """The rules in force that a process of this vault kept last. An earlier release kept a name as it was typed."""
    from . import state_paths

    try:
        kept = json.loads((state_paths.vault_state_dir(vault_root) / KEPT_RULES_FILENAME).read_bytes())
        return _Rules(_KEPT, str(kept["fingerprint"]), {
            name: [_one_spelling(str(x)) for x in kept[name]] for name in _empty_policy()})
    except (OSError, ValueError, TypeError, KeyError):
        return None


def _decided(vault_root: Path, key: str, raw: bytes, signature: _PolicySignature) -> _Rules:
    """The rules in force once these bytes are read.

    Bytes without a fault decide alone. Beside a fault a folder stays closed that either the rules in force before or
    an entry that reads closes, so a slip opens nothing that was closed, however many slips follow each other. That
    holds too when the same faulty bytes are saved again, and when another process keeps more folders closed.
    """
    source = hashlib.sha256(raw).hexdigest()
    cached = _CACHE.get(key)
    if cached is not None and cached.source == source and (cached.fault is None or _stands(vault_root, cached, signature)):
        return replace(cached, signature=signature)
    reading = read_config(raw)
    if reading.fault is None:
        return _Rules(signature, _identity(raw, reading.tiers), reading.tiers, source)
    beside = kept_stamp(vault_root)  # Before the copy is read, so a copy that moves after this is read again.
    earlier = _in_force(vault_root, key)
    fingerprint, tiers = _joined(earlier, raw, reading.tiers)
    return _Rules(
        signature, fingerprint, tiers, source,
        f"{ACCESS_FILENAME} has a fault: {reading.fault}. Until it is corrected, a folder is closed only if the rules"
        " in force before or another entry of the file closes it, so a folder that you mean to hide may be open.",
        known=reading.parsed or bool(earlier),
        beside=beside,
    )


def _stands(vault_root: Path, cached: _Rules, signature: _PolicySignature) -> bool:
    """Whether `cached` still decides for the file with this stat.

    Rules that were read well do. Rules beside a fault do until another process keeps other ones.
    """
    return cached.signature == signature and (cached.fault is None or cached.beside == kept_stamp(vault_root))


def _keep(vault_root: Path, rules: _Rules, *, joined: bool) -> None:
    """Keep the rules in force for the next process. A vault without a state folder keeps none.

    Each process keeps what it read, the read door too, because only one may have read a file before it breaks. The
    file is checked again just before the copy takes its place, so a slow process puts no older rules back. Rules that
    were `joined` with the copy also check the copy, so that no process writes over the folders of another one.
    """
    from . import durable_write, state_paths

    def unmoved() -> None:
        if policy_file_stamp(vault_root) != rules.signature:
            raise ValueError("the access file changed after it was read")
        if joined and kept_stamp(vault_root) != rules.beside:
            raise ValueError("another process kept its rules")

    text = json.dumps({"fingerprint": rules.fingerprint, **rules.tiers}, sort_keys=True) + "\n"
    try:
        target = state_paths.vault_state_dir(vault_root) / KEPT_RULES_FILENAME
        if target.parent.is_dir() and not (target.is_file() and target.read_bytes() == text.encode("utf-8")):
            durable_write.replace_text(target, text, newline="", recheck=unmoved)
    except (OSError, ValueError) as error:
        log.warning("could not keep a copy of the access rules (%s)", type(error).__name__)


def _degraded_state(vault_root: Path, key: str) -> _PolicyState:
    """Resolve a transient stat/read failure without opening what is closed.

    The rules in force stay so under their own fingerprint — and they are
    reused REGARDLESS of whether the stat signature moved. So nothing that they
    close opens; a folder that the unread bytes add stays open until the next
    successful read, and the owner is told that the file cannot be opened. With
    no rules to fall back on there is nothing safe to serve, so every path is
    excluded until a read succeeds. Processes that remember different folders keep all of them for each other.
    """
    signature, beside = policy_file_stamp(vault_root), kept_stamp(vault_root)
    earlier = _in_force(vault_root, key)
    if earlier:
        rules = _Rules(signature, *_joined(earlier, b"", _empty_policy()), beside=beside)
        _keep(vault_root, rules, joined=True)
        return _bound_to_areas(rules), rules.tiers, False
    return UNAVAILABLE_POLICY_FINGERPRINT, _empty_policy(), True


def _unread(vault_root: Path, key: str, error: OSError) -> _PolicyState:
    """The state while the file cannot be opened, noted for the owner."""
    state = _degraded_state(vault_root, key)
    after = "Every page stays hidden until it can be read." if state[2] else "The rules in force before stay in force."
    _UNOPENED[key] = f"{ACCESS_FILENAME} cannot be opened ({type(error).__name__}). {after}"
    return state


def unread_rules(vault_root: Path) -> str | None:
    """What the owner must know while `_access.yaml` does not decide alone or an entry misses its folder, else None."""
    unbounded_policy_state(vault_root)
    key = str(access_config_path(vault_root))
    rules = _CACHE.get(key)
    return _UNOPENED.get(key) or (None if rules is None else rules.fault or _other_case(vault_root, rules.tiers))


def _other_case(vault_root: Path, tiers: dict[str, list[str]]) -> str | None:
    """Which entry covers nothing because the vault spells its folder in another letter case, else None.

    The text names the place in the file and not the folder, because every reply to the owner carries it.
    """
    from . import layout  # It imports modules that import this one.

    for tier, entries in tiers.items():
        for number, entry in enumerate(entries, start=1):
            places = layout.tier_selectors((entry,))
            found = [(place, _as_spelled(root, place)) for place in places for root in (managed_root(vault_root), vault_root)]
            if any(spelled for _, spelled in found) and all(spelled != place for place, spelled in found):
                return (f"Entry {number} under `{tier}:` in {ACCESS_FILENAME} covers nothing, because the vault spells"
                        " that name with other capital letters. Write it as the vault does.")
    return None


def _as_spelled(folder: Path, entry: str) -> str | None:
    """`entry` with the letter case of the names below `folder`, or None when nothing there has its name."""
    names = []
    for step in entry.split("/"):
        try:
            exact, folded = _names_in(folder, folder.stat().st_mtime_ns)
        except OSError:
            return None
        spelled = step if step in exact else folded.get(step.casefold())
        if spelled is None:
            return None
        names.append(spelled)
        folder /= exact[spelled]
    return "/".join(names)


@functools.lru_cache(maxsize=64)
def _names_in(folder: Path, _changed: int) -> tuple[dict[str, str], dict[str, str]]:
    """The names in `folder` by the spelling that a rule has for them, and those spellings by their lower case."""
    exact = {_one_spelling(name): name for name in os.listdir(folder)}
    return exact, {spelled.casefold(): spelled for spelled in exact}


class _Loader(yaml.SafeLoader):
    """The loader that keeps a tag that the author wrote apart from the type that YAML gives a plain name."""

    def compose_scalar_node(self, anchor: str | None) -> yaml.ScalarNode:
        written = self.peek_event().tag
        node = super().compose_scalar_node(anchor)
        if node.tag == written != "tag:yaml.org,2002:str":
            node.tag = f"!{written}"
        return node


def read_config(raw: bytes) -> Reading:
    """Read the bytes of `_access.yaml`. Each entry is relative to the managed root.

    A name is the text that its author wrote: a folder called `No` or `1.10` is no boolean and no number. One name in
    place of a list is a list of one, the names that a mapping lists count like list entries, and a tier that is
    written twice holds both. Whatever else the bytes say is a fault, because an entry that is passed over leaves a
    folder open that its author closed. The entries beside a fault are still read.
    """
    tiers = _empty_policy()
    try:
        loader = _Loader(raw.decode("utf-8"))
        try:
            document = loader.get_single_node()
            if isinstance(document, yaml.MappingNode):
                loader.flatten_mapping(document)
        finally:
            loader.dispose()
    except UnicodeError:
        return Reading(tiers, "it is not UTF-8 text", whole=False, parsed=False)
    except RecursionError:
        return Reading(tiers, "it holds lists too far inside each other", whole=False, parsed=False)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        return Reading(tiers, "it is not valid YAML" + (f" (line {mark.line + 1})" if mark else ""), whole=False, parsed=False)
    if document is None or _is_null(document):
        return Reading(tiers)
    if not isinstance(document, yaml.MappingNode):
        return Reading(tiers, "it must name the folders under `readonly:` or `excluded:`", whole=False)
    faults: list[str] = []
    whole = True
    for name, value in document.value:
        if not isinstance(name, yaml.ScalarNode) or name.value not in tiers:
            faults.append(f"line {name.start_mark.line + 1} is neither `readonly:` nor `excluded:`")
            continue
        for entry, beside in [] if _is_null(value) else _names(value):
            fault = beside or _entry_fault(entry, alone=entry is value)
            if fault is not None:
                faults.append(f"line {entry.start_mark.line + 1} {fault}")
                whole = False
            if isinstance(entry, yaml.ScalarNode) and not _is_null(entry):
                tiers[name.value].append(_entry(entry.value))
    return Reading(tiers, faults[0] if faults else None, whole)


def _names(node: yaml.Node) -> list[tuple[yaml.Node, str | None]]:
    """The entries of a tier: its items, the keys of a mapping, or the one name that stands in place of a list.

    Each comes with the fault of its place, if it has one.
    """
    if isinstance(node, yaml.MappingNode):
        return [part for key, value in node.value for part in ((key, None), *_beside(value))]
    if isinstance(node, yaml.SequenceNode):
        return [part for item in node.value
                for part in (_names(item) if isinstance(item, yaml.MappingNode) else [(item, None)])]
    return [(node, None)]


def _beside(value: yaml.Node) -> list[tuple[yaml.Node, str | None]]:
    """What stands behind the colon of a name. `Private:` and `Private: true` name `Private` and nothing else.

    `Personal: [Diary]` means a tree to its author, and `path: Private` a label. The name closes whatever it means,
    the text behind the colon closes too, and the owner hears that the line may not say what they meant.
    """
    if _is_null(value) or (isinstance(value, yaml.ScalarNode) and value.tag == "tag:yaml.org,2002:bool"):
        return []
    return [(value, "has a colon behind a name; write each folder on its own line after a dash")]


def _entry_fault(entry: yaml.Node, *, alone: bool) -> str | None:
    """Why this entry may not close the folder that its author meant, else None."""
    if not isinstance(entry, yaml.ScalarNode):
        return "is a list inside a list"
    if _is_null(entry) or not _entry(entry.value):
        return "names no folder"
    if not entry.tag.startswith("tag:yaml.org,2002:"):
        return "starts with `!`; put the name in quotes"
    if alone and entry.value.startswith("-"):
        return "needs a space after the dash"
    if entry.start_mark.line != entry.end_mark.line or (alone and "," in entry.value):
        return "reads as one folder name; write each folder on its own line after a dash"
    if "*" in entry.value:
        return "holds a `*`, which matches nothing; name the folder alone"
    if any("\ud800" <= char <= "\udfff" for char in entry.value):
        return "holds half a character, which no text file can hold; write the name as it is"
    if _slashes(entry.value).casefold() == managed_root_rel(layout=Layout.NESTED).casefold():
        return "names the whole managed folder; name a folder inside it"
    return None


def _is_null(node: yaml.Node) -> bool:
    return isinstance(node, yaml.ScalarNode) and node.tag == "tag:yaml.org,2002:null"


def _entry(value: str) -> str:
    """One authored folder without the managed folder in front, which the author may write in any letter case."""
    path = posixpath.normpath(_slashes(value))
    path = "" if path == "." else path
    inside = managed_split(path, key=str.casefold, layout=Layout.NESTED)
    return _one_spelling(path if inside is None else inside)


def _one_spelling(path: str) -> str:
    """`path` with each name as a door looks it up, so a rule holds for a file however its name is spelled.

    An accent can be one character or two, and a letter can have a full-width form. A door finds the file under each.
    """
    if path.isascii():
        return path
    from .reserved_paths import name_key  # reserved_paths imports modules that import access.

    return "/".join(map(name_key, path.split("/")))


def _slashes(value: str) -> str:
    return value.replace("\\", "/").strip("/")


def _identity(raw: bytes, tiers: dict[str, list[str]]) -> str:
    """The identity of these bytes as they are read now.

    Up to v0.259 an entry with the managed folder in front, one name in place of a list and a name that YAML types
    matched no page. A name outside ASCII matched one spelling of a file. An index of that time counts as current while
    the identity stays, so such bytes get a new one. Every other file keeps the hash of its bytes, and its indexes. The
    order of `tiers` beside a fault is not the file's, so the comparison leaves it out.
    """
    plain = hashlib.sha256(raw).hexdigest()
    try:
        before = yaml.safe_load(raw)
        before = before if isinstance(before, dict) else {}
        lists = {name: before.get(name) or [] for name in tiers}
        same = all(isinstance(lists[name], (list, dict)) and sorted(_slashes(str(x)) for x in lists[name]) == sorted(tiers[name])
                   for name in tiers)
    except Exception:  # noqa: BLE001 - a tag or a long number can fail in any way, and then no earlier reading exists
        same = not any(tiers.values())
    if same and all(map(str.isascii, (x for entries in tiers.values() for x in entries))):
        return plain
    return hashlib.sha256(f"{plain}\0{json.dumps(tiers, sort_keys=True)}".encode()).hexdigest()


def _policy_state(vault_root: Path) -> tuple[str, dict[str, list[str]], bool]:
    """Return ``(fingerprint, config, fail_closed)`` for the access policy.

    An ABSENT file is a real state carrying the stable ``missing`` identity:
    only the built-in defaults apply. A stat/read ERROR is not a state — it is
    a transient failure, and is resolved by :func:`_degraded_state` rather than
    by installing (or caching) an empty policy. Bytes with a fault leave the
    earlier rules in force beside every entry that reads (`_decided`). With no
    earlier rules those entries apply alone, so that a first slip neither empties
    every index nor shuts out an owner who cannot edit the file. Each of these
    is told to the owner (`unread_rules`).
    """
    bound = _BOUND_ACCESS_POLICY.get()
    if bound is not None and (vault_root is bound[0] or Path(vault_root) == bound[0]):
        return bound[1]
    path = access_config_path(vault_root)
    key = str(path)
    try:
        signature = _policy_signature(path)
    except FileNotFoundError as error:
        if path.is_symlink():  # A link whose target is gone is a file that cannot be opened, not a file that nobody made.
            return _unread(vault_root, key, error)
        _CACHE.pop(key, None)
        _UNOPENED.pop(key, None)
        return MISSING_POLICY_FINGERPRINT, _empty_policy(), False
    except OSError as error:
        log.warning(
            "could not stat %s (%s); retaining the last known-good access policy",
            path.name,
            error,
        )
        return _unread(vault_root, key, error)
    cached = _CACHE.get(key)
    if cached is not None and _stands(vault_root, cached, signature):
        _UNOPENED.pop(key, None)
        return _bound_to_areas(cached), cached.tiers, False
    try:
        raw = path.read_bytes()
    except OSError as error:
        # Deliberately no FileNotFoundError branch here. The file was present
        # at stat, so its disappearance before the read is a RACE — a
        # delete-then-write save from an editor or sync client — not a settled
        # absence. Treating it as one both widened visibility and popped the
        # last known-good entry, destroying the fallback every later transient
        # error depends on. Only an absence seen at stat position (above) is
        # the genuine missing-policy identity.
        log.warning(
            "could not read %s (%s); retaining the last known-good access policy",
            path.name,
            error,
        )
        return _unread(vault_root, key, error)
    rules = _decided(vault_root, key, raw, signature)
    if rules.fault is not None:
        log.warning("%s", rules.fault)
    if rules.known:
        _keep(vault_root, rules, joined=rules.fault is not None)
    _CACHE[key] = rules
    _UNOPENED.pop(key, None)
    return _bound_to_areas(rules), rules.tiers, False


def _kb_relative(rel_path: str, translated_for: Layout | None = None) -> str:
    """Strip a leading `<managed root>/` so config entries are KB-relative.

    Callers pass either form (``<managed root>/Reference/x.md`` or
    ``Reference/x.md``); both normalize to the same KB-relative key, and so does each spelling of a name.
    """
    rel = rel_path.replace("\\", "/").strip("/")
    if "//" in rel or "/." in rel or rel.startswith("."):
        # A door opens `a/../b` and `./b` as `b`, so the rules judge the place that is opened.
        rel = posixpath.normpath(rel)
    parts = rel.split("/")
    below = managed_split_parts(parts, key=str.casefold, layout=translated_for)
    return _one_spelling(rel if below is None else "/".join(below))


def _place(entry: str) -> str:
    return entry.replace("\\", "/").strip("/")


def _within(entry: str, places: set[str]) -> bool:
    """Whether the folder that `entry` names, or one around it, is in `places`: one lookup for each level of the path."""
    place = _place(entry)
    while place and place not in places:
        place = place.rpartition("/")[0]
    return bool(place)


def _under(prefix: str, kb_rel: str) -> bool:
    """True if `kb_rel` is the subtree `prefix` or anything inside it."""
    p = _place(prefix)
    return bool(p) and (kb_rel == p or kb_rel.startswith(p + "/"))


def _matches(prefixes: list[str], kb_rel: str, *, translated: bool = False) -> bool:
    # layout imports modules that import access, so it waits for the first call.
    from . import layout

    # A tier is authored against the wrapper; the served layout reads it, and the file stays as written.
    values = prefixes if translated else layout.tier_selectors(tuple(prefixes))
    places = layout.tier_places(kb_rel)
    return any(_under(p, place) for p in values for place in places)


def in_append_only_area(kb_rel: str) -> bool:
    """Whether a top folder that only `add` and `preserve` write to holds `kb_rel`, as `_kb_relative` gives it."""
    from . import layout

    # Case-insensitive: an uppercase `SOURCES/` aliases the real `Sources/` on a
    # case-insensitive filesystem, and the tier must not depend on path casing.
    heads = {place.split("/", 1)[0].casefold() for place in layout.tier_places(kb_rel)}
    return not heads.isdisjoint(area.casefold() for area in append_only_areas())


def matches_below(prefixes: list[str], folder: str) -> bool | None:
    """Whether `_matches(prefixes, _kb_relative(path))` holds for every path below `folder` (True), for none
    (False), or maybe for some (None).

    A path below `folder`, which ends with ``/``, starts with it and ends with a file name.
    """
    # layout imports modules that import access, so it waits for the first call.
    from . import layout

    form = _kb_relative(folder + "x")[:-1]
    if layout.in_former_folder(form):
        return None if prefixes else False  # a tier can name the new place of some files below it
    if form and _matches(prefixes, form.rstrip("/")):
        return True
    # A tier is authored against the wrapper: its prefixes are read in the served layout, as `_matches` reads them.
    inside = (prefix.replace("\\", "/").strip("/") for prefix in layout.tier_selectors(tuple(prefixes)))
    return None if any(prefix and prefix.startswith(form) for prefix in inside) else False


def access_tier(vault_root: Path, rel_path: str) -> str:
    """Return the tier governing `rel_path` (vault-relative, either prefix form).

    Resolution order: fail-closed → excluded → readonly (config) →
    append-only (Sources/Evidence) → read-write.
    """
    _fingerprint, cfg, fail_closed = _policy_state(vault_root)
    if _excluded_under(vault_root, cfg, fail_closed, rel_path):
        return TIER_EXCLUDED
    return tier_in(cfg, rel_path)


def tier_in(cfg: dict[str, list[str]], rel_path: str, *, translated_for: Layout | None = None) -> str:
    """The tier that the parsed config `cfg` gives `rel_path`, for a caller that holds a config of its own."""
    kb_rel = _kb_relative(rel_path, translated_for)
    if _matches(cfg["excluded"], kb_rel, translated=translated_for is not None):
        return TIER_EXCLUDED
    if _matches(cfg["readonly"], kb_rel, translated=translated_for is not None):
        return TIER_READONLY
    if in_append_only_area(kb_rel):
        return TIER_APPEND_ONLY
    return TIER_READ_WRITE


def _excluded_under(vault_root: Path, cfg: dict[str, list[str]], fail_closed: bool, rel_path: str) -> bool:
    """Whether one read of the policy puts `rel_path` in the `excluded` tier.

    A deleted file keeps the tier of the place it was deleted from: a folder that closes later closes its copy too.
    """
    if fail_closed:
        # The policy file exists but has never been read successfully in this
        # process. Falling back to the built-in defaults here would publish
        # every `excluded` tree, so refuse the whole vault until a read lands.
        return True
    if not cfg["excluded"]:
        return False
    if _matches(cfg["excluded"], _kb_relative(rel_path)):
        return True
    from . import trash_metadata  # trash_metadata imports modules that import access.

    origin = trash_metadata.deleted_from(vault_root, rel_path)
    return origin is not None and _matches(cfg["excluded"], _kb_relative(origin))


def places_above(vault_root: Path, rel_path: str) -> set[str]:
    """Each place that closes `rel_path` when the `excluded` tier names it: its own and each folder around it.

    A deleted file has the places that it was deleted from too. With `closed_places` this gives the answer of
    `is_indexable` also later, when the file is gone and only digests of these places are left.
    """
    from . import layout, trash_metadata  # both import modules that import access.

    origin = trash_metadata.deleted_from(vault_root, rel_path)
    places = {place for rel in (rel_path, origin) if rel is not None for place in layout.tier_places(_kb_relative(rel))}
    return {"/".join(parts[:end]) for place in places for parts in (place.split("/"),) for end in range(1, len(parts) + 1)}


def closed_places(vault_root: Path) -> set[str] | None:
    """The places that the `excluded` tier closes now, or None while an unreadable policy closes the whole vault."""
    from . import layout

    _fingerprint, cfg, fail_closed = _policy_state(vault_root)
    return None if fail_closed else {_place(entry) for entry in layout.tier_selectors(tuple(cfg["excluded"]))} - {""}


def is_indexable(vault_root: Path, rel_path: str) -> bool:
    """False only for `excluded` paths — everything else is searchable."""
    return access_tier(vault_root, rel_path) != TIER_EXCLUDED


def indexable_filter(vault_root: Path) -> tuple[str, Callable[[str], bool] | None]:
    """`is_indexable` bound to one read of the live policy, with that read's fingerprint.

    For a caller that judges many paths, or caches what it judged under the fingerprint. The
    predicate is None when that policy excludes nothing, so such a caller skips the check. Each
    call of `is_indexable` stats the policy file; this predicate judges every path without a syscall.
    """
    fingerprint, cfg, fail_closed = _policy_state(vault_root)
    if not fail_closed and not cfg["excluded"]:
        return fingerprint, None
    return fingerprint, lambda rel_path: not _excluded_under(vault_root, cfg, fail_closed, rel_path)


def request_indexable_filter(vault_root: Path) -> tuple[str, Callable[[str], bool] | None]:
    """`indexable_filter` as this request first read the policy, so that its decisions agree.

    Outside a request scope (`state_paths.request_memo_scope`), and under a bound bounded policy,
    each call reads.
    """
    bound = _BOUND_ACCESS_POLICY.get()
    if bound is not None and (vault_root is bound[0] or Path(vault_root) == bound[0]):
        return indexable_filter(vault_root)
    return state_paths.request_memo(
        "access-exclusion", (str(vault_root),), lambda: indexable_filter(vault_root),
    )


def outside_excluded(
    vault_root: Path, visible: Callable[[str], bool] | None
) -> Callable[[str], bool] | None:
    """`visible` without the pages in an `excluded` folder, or None when neither leaves a page out.

    For a filter that a name or a link resolves over: such a page is no page for any caller, the
    owner too. No name leads to it, and it never makes the name of an open page ambiguous.
    """
    indexable = indexable_filter(vault_root)[1]
    if indexable is None or visible is None:
        return indexable or visible
    return lambda path: indexable(path) and visible(path)


def without_excluded(vault_root: Path, value: Any) -> Any:
    """A collected or stored report without each list entry and each member that is, or names, an `excluded` file.

    For upkeep that works on every page and then tells what it did, and for a receipt that is older than the
    closing of a folder. An entry of a list, or a member, goes when it is such a path or holds one directly. With
    no folder closed it is `value` itself.
    """
    indexable = indexable_filter(vault_root)[1]
    if indexable is None:
        return value

    def path(item: Any) -> bool:
        return isinstance(item, str) and "/" in item and not indexable(item)

    def closed(item: Any) -> bool:
        return path(item) or (isinstance(item, Mapping) and any(map(path, item.values())))

    def kept(item: Any) -> Any:
        if isinstance(item, Mapping):
            return {name: kept(member) for name, member in item.items() if not path(name) and not closed(member)}
        if isinstance(item, (list, tuple)):
            return type(item)(kept(entry) for entry in item if not closed(entry))
        return item

    return kept(value)


def names_excluded(vault_root: Path, value: Any) -> bool:
    """Whether a stored record names an `excluded` file at any depth, for a record that means nothing without it."""
    indexable = indexable_filter(vault_root)[1]

    def names(item: Any) -> bool:
        if isinstance(item, Mapping):
            return any(map(names, item)) or any(map(names, item.values()))
        if isinstance(item, (list, tuple)):
            return any(map(names, item))
        return isinstance(item, str) and "/" in item and not indexable(item)

    return indexable is not None and names(value)


def open_rows(
    conn: sqlite3.Connection, vault_root: Path, *columns: str,
    rules: tuple[str, Callable[[str], bool] | None] | None = None,
) -> str:
    """A SQL condition that keeps a stored row while each file that `columns` name is outside every `excluded` folder.

    A row can be older than the closing of a folder. It is empty while no folder is closed, so such a query stays
    as it is. `rules` is an `indexable_filter` that the caller read already, so that both follow one reading.
    """
    indexable = (rules or indexable_filter(vault_root))[1]
    if indexable is None:
        return ""
    # A page has many rows, and this one read of the rules gives each path one answer.
    is_open = functools.cache(indexable)
    conn.create_function("exomem_is_open", len(columns), lambda *paths: all(not path or is_open(path) for path in paths))
    return f"exomem_is_open({', '.join(columns)})"


def refuse_if_excluded(vault_root: Path, rel_path: str) -> bool:
    """True when `rel_path` is `excluded` and a read surface must refuse it.

    The single shared enforcement point every direct-read surface (get_page,
    overview, query_data, video_frames, epistemic_graph) consults at its
    path-resolve point. Refusal must be rendered indistinguishable from a
    missing path by the caller (same code/shape/text, no path echo) — this
    helper only answers "is this excluded", not how to report it.
    """
    return access_tier(vault_root, rel_path) == TIER_EXCLUDED


#: How a folder that `_access.yaml` closes opens again, for the answer to a tool that would open it.
PERSON_OPENS = "To open a folder, a person edits the file by hand or on the command line."
OWNER_OF_A_CELL_OPENS = "To open a folder, save the file without its entry."


def who_opens() -> str:
    """How a folder that `_access.yaml` closes opens again, for the answer to this caller."""
    return OWNER_OF_A_CELL_OPENS if _owns_this_cell() else PERSON_OPENS


def _owns_this_cell() -> bool:
    """Whether the caller is the owner of the Cloud cell that this process serves, with no narrower read view."""
    from . import cloud_cell
    from .governance import principal, raw_protection

    who = principal.effective_principal()
    return cloud_cell.cloud_mode_enabled() and raw_protection.is_owner(who) and who.read_view is None


def _lists_plainly(text: str) -> bool:
    """Whether the text repeats no part and nests no deeper than lists of folders do, so every read takes it whole."""
    depth = 0
    try:
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            depth += isinstance(event, yaml.CollectionStartEvent) - isinstance(event, yaml.CollectionEndEvent)
            if isinstance(event, yaml.AliasEvent) or depth > 8:
                return False
    except yaml.YAMLError:  # `read_config` says what is wrong.
        pass
    return True


def rules_refusal(vault_root: Path, rel_path: str, text: str | None) -> str | None:
    """Why this caller may not change the access rules in this way, else None. Every writing door asks here.

    A tool may add an entry to `_access.yaml`. It never takes one out and never weakens one, because the owner alone
    opens a folder: by hand or on the command line. So the new text must close and protect all that the rules in force
    do now. `text` is the whole new text at `rel_path`. It is None when a door moves, deletes or fills that place, which
    no tool does to the access file. The answer quotes no entry. A path that holds no access rules gets None.

    The owner of a Cloud cell has no other door to the file, so there their assistant takes an entry out too. This ends
    when they have a page of their own to open a folder. No caller saves a text that a later read could not take whole.
    """
    from . import layout  # It imports modules that import this one, as `principal` does.
    from .governance import principal

    if principal.effective_principal().surface in {"cli", "library"}:  # nosemgrep: ep-word-membership -- closed local ingress surfaces, not a vocabulary
        return None
    root = Path(vault_root)
    if not holds_access_rules(root, rel_path) and not (text is None and holds_linked_rules(root, rel_path)):
        return None
    # A path through the file would put a folder in its place, whatever the text.
    if text is None or holds_access_rules(root, posixpath.dirname(rel_path.replace("\\", "/"))):
        return (f"a tool can add a folder to `{ACCESS_FILENAME}`, but it cannot move or delete the file, or put something "
                f"else in its place. {who_opens()}")
    raw = text.encode("utf-8", "surrogatepass")
    if len(raw) > PUBLICATION_POLICY_MAX_BYTES:
        return (f"the new text of `{ACCESS_FILENAME}` is longer than {PUBLICATION_POLICY_MAX_BYTES // 1024} KiB, and no "
                f"longer file is read everywhere. Shorten it, and keep every entry that the file has now. {who_opens()}")
    if not _lists_plainly(text):
        return (f"the new text of `{ACCESS_FILENAME}` repeats a part with `*`, or holds lists far inside each other. Write "
                f"each folder on its own line, and keep every entry that the file has now. {who_opens()}")
    after = read_config(raw)
    if after.fault is not None:
        return (f"the new text of `{ACCESS_FILENAME}` has a fault: {after.fault}. Correct it, and keep every entry that "
                f"the file has now. {who_opens()}")
    if _owns_this_cell():
        return None
    _fingerprint, now, fail_closed = _policy_state(root)
    closed = {_place(entry) for entry in layout.tier_selectors(tuple(after.tiers["excluded"]))}
    held = closed | {_place(entry) for entry in layout.tier_selectors(tuple(after.tiers["readonly"]))}
    if fail_closed or any(
        entry and not _within(entry, kept)
        for tier, kept in (("excluded", closed), ("readonly", held))
        for entry in layout.tier_selectors(tuple(now[tier]))
    ):
        return (f"the new text of `{ACCESS_FILENAME}` no longer closes or protects a folder that the file covers now. "
                f"Keep every entry in its list and add the new one. {PERSON_OPENS}")
    return None


def holds_linked_rules(root: Path, folder: str) -> bool:
    """Whether the access file is a link into `folder`, so that the folder takes the rules along."""
    rules = access_config_path(root)
    try:
        return rules.is_symlink() and rules.resolve().is_relative_to((root / folder).resolve())
    except (OSError, RuntimeError, ValueError):  # The link leads to itself or to another drive.
        return False


def writable_reason_among(vault_root: Path, rel_paths: Iterable[str]) -> str | None:
    """The first refusal for one of the paths that a door moves, deletes or fills, from one read of the policy.

    It is a refusal that `writable_reason` gives, or that `rules_refusal` gives for the place of the access file.
    """
    rel_paths = tuple(rel_paths)
    for rel_path in rel_paths:
        if (refusal := rules_refusal(vault_root, rel_path, None)) is not None:
            return refusal
    _fingerprint, cfg, fail_closed = _policy_state(vault_root)
    if not fail_closed and not cfg["excluded"] and not cfg["readonly"]:
        return None
    tiers = (TIER_EXCLUDED if _excluded_under(vault_root, cfg, fail_closed, rel_path) else tier_in(cfg, rel_path)
             for rel_path in rel_paths)
    return next((reason for tier in tiers if (reason := _tier_refusal(tier)) is not None), None)


def protects_below(vault_root: Path, folder: str) -> bool:
    """Whether the policy names a protected path below `folder`.

    The rules alone decide it, so the answer tells nothing about what an excluded folder holds.
    """
    _fingerprint, cfg, fail_closed = _policy_state(vault_root)
    form = folder.replace("\\", "/").strip("/") + "/"
    return fail_closed or any(matches_below(cfg[tier], form) is not False for tier in ("excluded", "readonly"))


def writable_reason(vault_root: Path, rel_path: str) -> str | None:
    """None if the path accepts ordinary writes; else a refusal reason.

    `readonly` and `excluded` are HARD refusals (no override). `append-only`
    is refused here too — those trees are written via `add`/`preserve`, not the
    general write tools — mirroring the existing append-only guard.
    """
    return _tier_refusal(access_tier(vault_root, rel_path))


def _tier_refusal(tier: str) -> str | None:
    if tier == TIER_EXCLUDED:
        return "path is in an `excluded` tree (_access.yaml): not writable and not indexed"
    if tier == TIER_READONLY:
        return "path is in a `readonly` tree (_access.yaml): findable but write-protected"
    return None

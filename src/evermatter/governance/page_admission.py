"""Caller-independent selector facts, derived with canonical page bytes (store design D13).

The table holds no policy membership or caller verdict. Every reader evaluates the current policy
through membership's own kernel, at the snapshot that holds the page's hash. Missing or older facts
leave the scalar release chain in charge.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import asdict, fields
from pathlib import Path

from .. import document_containers, find_corpus, vault
from ..find_types import ParsedPage
from ..kbdir import managed_root_rel
from . import bridges, membership, raw_protection, trusted_views
from .policy import Policy

# Bump when normalized subjects or the simple-page proof change; independent of policy revisions.
# Version 2: a fence behind repeated byte-order marks is ambiguous metadata (`frontmatter_valid` False).
# Version 3: a list, nested list or set under `project`/`projects` names each item (`all_projects`).
# Version 4 treats a header that exceeds the YAML merge budget as unreadable.
# Version 5 trims project names and ignores blank names.
FACTS_VERSION = 5


def create_schema(conn: sqlite3.Connection) -> None:
    """Create governance's derived table, inside the caller's transaction."""
    conn.execute("""CREATE TABLE IF NOT EXISTS page_admission(
        path TEXT PRIMARY KEY,
        sha256 TEXT NOT NULL,
        facts_version INTEGER NOT NULL,
        simple INTEGER NOT NULL CHECK(simple IN (0, 1)),
        subject TEXT NOT NULL
    )""")


def simple_page(path: str, raw: bytes, page: ParsedPage | None) -> bool:
    """Whether one page's scopes determine its content floor and release selection."""
    return scope_parents(path, raw, page) == () and not raw_protection.marked(path)


def scope_parents(path: str, raw: bytes, page: ParsedPage | None) -> tuple[str, ...] | None:
    """The other pages whose bytes this page's scopes and content floors read.

    `()` for none, and the one inheritance parent (`membership.inheritance_edge`) of an extraction
    part or a scene frame. None when they read anything else: a container binding, a bridge's
    sources, collection state, or a frontmatter that the normalized parse reads differently. A RAW
    marking is not judged here: its floor reads the caller's authority, not another page.
    """
    return scope_reading(path, raw, page)[0]


def scope_reading(path: str, raw: bytes, page: ParsedPage | None) -> tuple[tuple[str, ...] | None, str]:
    """`scope_parents` with the reason it gave None, named for the census that counts each kind of exception.

    The reason is empty when the parents are known. Each name stands for the one condition below that
    failed, so the census reads the same conditions the proof applies and keeps no copy of them.
    """
    from ..collection_store import ownership as collections
    from ..vault_store import ownership

    if page is None:
        return None, "not_markdown"
    if not page.frontmatter_valid:
        return None, "unreadable_frontmatter"
    try:
        # Indexing can recover from invalid values. Admission still needs proof that the raw metadata can be read.
        frontmatter, _, _ = vault.parse_frontmatter(raw.decode("utf-8"), reject_invalid_values=True)
    except (UnicodeDecodeError, vault.FrontmatterError):
        return None, "unreadable_frontmatter"
    # Custody reads raw bytes; normalized Markdown must agree before it can prove any claim absent.
    if frontmatter != page.frontmatter:
        return None, "frontmatter_disagreement"
    if not (ownership.classify(path) is ownership.Ownership.PAGE and ownership.is_markdown(path)):
        return None, "outside_page_ownership"
    # A container claim names its parent through a stored binding, which no path names.
    if "container_member" in frontmatter:
        return None, "container_child"
    # Parse bridge metadata before treating the page as independent of its sources.
    if bridges.parse_bridge_frontmatter(frontmatter) != (None, None):
        return None, "bridge"
    if document_containers.in_payload_tree(path):
        return None, "payload_tree"
    if collections.relevant(path):
        return None, "collection_layer"
    part, frame = "part_of" in frontmatter, "parent_media" in frontmatter
    if not (part or frame):
        return (), ""
    edge = membership.inheritance_edge(path, part_of=part, parent_media=page.parent_media)
    # Exactly one of these closed extraction and frame claims, with the edge membership reads for it.
    # A claim without its edge, or both claims, stays on the scalar dependency chain.
    if edge is None or part == frame or edge.kind != (membership.PART_EDGE if part else membership.FRAME_EDGE):
        return None, "inheritance_claim_without_its_edge"
    return (edge.parent,), ""


def replace_row(
    conn: sqlite3.Connection, path: str, raw: bytes | None, page: ParsedPage | None = None,
) -> None:
    """Replace the page's own facts or remove them, without reading a registry or deciding a caller."""
    from ..vault_store import ownership

    conn.execute("DELETE FROM page_admission WHERE path = ?", (path,))
    if raw is None or ownership.classify(path) is not ownership.Ownership.PAGE:
        return
    subject = None if page is None else stored_subject(page)
    conn.execute(
        "INSERT INTO page_admission(path, sha256, facts_version, simple, subject) VALUES (?, ?, ?, ?, ?)",
        (path, hashlib.sha256(raw).hexdigest(), FACTS_VERSION, simple_page(path, raw, page),
         json.dumps(subject, sort_keys=True, separators=(",", ":"))),
    )


def stored_subject(page: ParsedPage) -> dict:
    """The page's own selector facts as the row stores them.

    The classes are derived lineage, which a page's bytes alone do not decide, so a reader adds them.
    """
    subject = asdict(membership.markdown_subject(page))
    del subject["sensitivity"]
    return subject


def derive_files(root: Path, conn: sqlite3.Connection) -> None:
    """Migration and verification derive the same owned files with the same subject function."""
    from ..vault_store import ownership

    for owned in ownership.iter_owned(root):
        if owned.ownership is not ownership.Ownership.PAGE:
            continue
        raw = (root / owned.rel).read_bytes()
        page = find_corpus.parse_page(
            root / owned.rel, 0, root, content=raw, resolved_relative=owned.rel,
        ) if owned.rel.lower().endswith(".md") else None
        replace_row(conn, owned.rel, raw, page)


#: The subject's fields and which of them hold a flag, read once: a request decodes one subject per page.
_SUBJECT_FIELDS = frozenset(field.name for field in fields(membership.MarkdownSubject)) - {"sensitivity"}
_SUBJECT_FLAGS = frozenset(field.name for field in fields(membership.MarkdownSubject) if field.type == "bool")


def _subject(raw: str, path: str, classes: tuple[str, ...] | None = None) -> membership.MarkdownSubject:
    value = json.loads(raw)
    if not isinstance(value, dict) or value.keys() != _SUBJECT_FIELDS:
        raise ValueError("incomplete selector facts")
    named = value["path"]
    if named != path or not isinstance(named, str):
        raise ValueError("selector facts name another page")
    for name, item in value.items():
        if name == "path":
            continue
        if name in _SUBJECT_FLAGS:
            if type(item) is not bool:
                raise ValueError("invalid selector fact flag")
            continue
        if type(item) is not list:
            raise ValueError("invalid selector fact values")
        for part in item:
            if type(part) is not str:
                raise ValueError("invalid selector fact values")
        value[name] = tuple(item)
    return membership.MarkdownSubject(**value, sensitivity=classes)


def decode_subject(text: str, path: str, classes: tuple[str, ...] | None = None) -> membership.MarkdownSubject:
    """The selector facts that a `page_admission` row holds for `path`; `ValueError` or `TypeError` when malformed.

    `classes` are the page's effective classes, which the row does not hold; None leaves them unproven.
    """
    return _subject(text, path, classes)


def _memo_text(text: str, classes: tuple[str, ...] | None) -> str:
    """The process map's key for one stored subject read with the page's classes; None stands for unproven classes.

    The subject text is compact JSON and holds no newline, so the newline separates the classes unambiguously.
    """
    return text if classes == () else f"{text}\n{json.dumps(classes)}"


#: Entries kept for each vault's scope sets. The bound sits above the 50,000-page case, so the load target never evicts.
_SCOPE_ENTRIES_MAX = 65_536
#: Summed subject-text bytes kept for each vault (the stored text is ASCII, so characters are bytes). It bounds the text and the page path inside it, not the whole memo: with about 245 B of table and string headers for each entry, one vault holds at most about 80 MiB.
_SCOPE_BYTES_MAX = 32 * 1024 * 1024
#: Distinct scope sets shared between entries: a vault has few, and a larger table means pages rarely agree, so sharing gains little and the table restarts.
_SCOPE_SHARED_MAX = 1_024


class _ScopeMemo:
    """One vault's scope sets, valid only under the header that every entry was evaluated with."""

    __slots__ = ("header", "entries", "size", "shared")

    def __init__(self, header: tuple) -> None:
        self.header = header
        #: Subject text to `(decoded path, scope set)`; the set is None when membership was unresolved.
        self.entries: OrderedDict[str, tuple[str, frozenset[str] | None]] = OrderedDict()
        self.size = 0
        #: One object for each distinct scope set, so equal sets across entries are stored once.
        self.shared: dict[frozenset[str], frozenset[str]] = {}


_SCOPE_MEMOS: dict[str, _ScopeMemo] = {}
_SCOPE_LOCK = threading.Lock()


def forget_scopes(vault_root: Path | None = None) -> None:
    """Hand back the scope-set memo of one vault, or of every vault; the next request fills it again."""
    with _SCOPE_LOCK:
        if vault_root is None:
            _SCOPE_MEMOS.clear()
        else:
            _SCOPE_MEMOS.pop(str(vault_root), None)


def _scope_header(root: Path, policy: Policy, memo: dict) -> tuple:
    """The facts version and every input of `membership.evaluate_subject` beyond the subject text.

    Read once for each request.
    """
    key = (__name__, "scope header", policy.fingerprint, managed_root_rel())
    kept = memo.get(key)
    if kept is None:
        kept = memo[key] = scope_header(root, policy)
    return kept


def scope_header(root: Path, policy: Policy) -> tuple:
    """The header of the process map of scope sets, computed anew: a caller that holds no request memo keeps it itself."""
    return (FACTS_VERSION, *membership.subject_inputs(root, policy))


def _remember(root: Path, header: tuple, touched: list[str], fresh: dict[str, tuple]) -> None:
    """Insert one request's new scope sets and drop the least recently used past the bounds, under one lock.

    A map under another header is replaced whole, so an entry never outlives its header.
    """
    with _SCOPE_LOCK:
        held = _SCOPE_MEMOS.get(str(root))
        if held is None or held.header != header:
            held = _SCOPE_MEMOS[str(root)] = _ScopeMemo(header)
        entries = held.entries
        for text in touched:
            if text in entries:
                entries.move_to_end(text)
        for text, (path, found) in fresh.items():
            if text not in entries:
                held.size += len(text)
            if found is not None:
                found = held.shared.setdefault(found, found)
            entries[text] = (path, found)
            entries.move_to_end(text)
        if len(held.shared) > _SCOPE_SHARED_MAX:
            held.shared.clear()
        while len(entries) > _SCOPE_ENTRIES_MAX or held.size > _SCOPE_BYTES_MAX:
            held.size -= len(entries.popitem(last=False)[0])


def _resolve(
    root: Path, policy: Policy, memo: dict, facts: dict, scopes: dict, pending: dict[str, tuple],
) -> None:
    """Fill the request's `scopes` for `pending` pages, evaluating only subjects that no earlier request did."""
    header = _scope_header(root, policy, memo)
    held = _SCOPE_MEMOS.get(str(root))
    # No lock for the reads: one lookup is atomic, and a map under another header is never read.
    known = held.entries if held is not None and held.header == header else {}
    touched, fresh = [], {}
    proven = membership.effective_classes_many(root, {path: fact[0] for path, fact in pending.items()}, policy)
    for path, (sha256, text, _size) in pending.items():
        classes = proven[path]
        if classes is None:
            scopes[(path, sha256)] = None  # Classes the store cannot prove withhold the page; nothing is kept.
            continue
        key = _memo_text(text, classes)
        entry = known.get(key)
        if entry is not None and entry[0] == path:  # a row that names another page is no hit
            scopes[(path, sha256)] = entry[1]
            touched.append(key)
            continue
        try:
            subject = _subject(text, path, classes)
        except (TypeError, ValueError):
            facts[path] = None  # Malformed derived state cannot supply a visibility proof.
            continue
        try:
            found = membership.evaluate_subject(root, subject, policy)
        except membership.MembershipUnresolved:
            found = None  # Unresolved stays unresolved: an empty set would release the page as unscoped.
        scopes[(path, sha256)] = found
        fresh[key] = (path, found)
    if touched or fresh:
        _remember(root, header, touched, fresh)


#: What `kept_scopes` answers for a subject that the process map holds no scope set for.
UNKNOWN = object()


def kept_scopes(
    root: Path, header: tuple, path: str, text: str, *, classes: tuple[str, ...] | None,
) -> frozenset[str] | None | object:
    """The scope set that the process map holds for one stored subject under `header`, or `UNKNOWN`.

    It evaluates nothing and reads no lookup, so a caller that answers many pages takes each hit at the cost of one
    dictionary read and pays a lookup scope only for a miss (`subject_scopes`). `classes` are the page's proven
    effective classes, which a class policy reads; None when
    the store cannot prove them, so a class policy leaves the page unresolved.
    """
    held = _SCOPE_MEMOS.get(str(root))
    if held is not None and held.header == header:
        entry = held.entries.get(_memo_text(text, classes))
        if entry is not None and entry[0] == path:  # a row that names another page is no hit
            return entry[1]
    return UNKNOWN


def subject_scopes(
    root: Path, policy: Policy, header: tuple, path: str, text: str, *, classes: tuple[str, ...] | None,
    assigner: Callable[[str], frozenset[str] | None] | None = None,
) -> frozenset[str] | None:
    """The scope set of one stored subject, from the process map under `header` or evaluated and kept on a miss.

    It reads no request memo, so a worker thread of a request takes it as the request's own thread does.
    None when the subject text is malformed or its membership is unresolved: the caller treats the page as
    one that no scope set describes. `classes` are the page's proven effective classes. `assigner` is the
    request's `membership.registry_assigner`, for a caller that asks for many pages.
    """
    kept = kept_scopes(root, header, path, text, classes=classes)
    if kept is not UNKNOWN:
        return kept  # type: ignore[return-value] - `UNKNOWN` is the only other answer
    try:
        subject = _subject(text, path, classes)
    except (TypeError, ValueError):
        return None
    try:
        found = (
            membership.evaluate_subject(root, subject, policy) if assigner is None
            else membership.evaluate_subject(root, subject, policy, assigner(path))
        )
    except membership.MembershipUnresolved:
        found = None  # Unresolved stays unresolved: an empty set would release the page as unscoped.
    _remember(root, header, [], {_memo_text(text, classes): (path, found)})
    return found


def scopes_many(
    root: Path, paths: list[str], policy: Policy, *, described: bool = False,
) -> dict[str, frozenset[str]]:
    """Resolve proven ordinary pages; every omitted path still needs the scalar chain.

    A captured file with a page beside it is omitted, because a restricted caller gets it only with that page.
    `described` keeps it, for a caller that asks `pages_beside` too or that nothing is withheld from.

    Facts and the per-page results live in the request's pinned snapshot. The keyed join proves the
    facts describe that snapshot's exact bytes, including when a concurrent commit is newer. A scope
    set depends only on the subject text and the header's inputs, so one process-wide map for each
    vault serves later requests and other caller views. It stores memberships, never a verdict.
    """
    from ..vault_store import read

    memo = read.request_memo(root)
    if memo is None:
        return {}
    unique_paths = dict.fromkeys(paths)
    facts = _facts(root, memo, unique_paths)
    scopes = memo.setdefault((__name__, "scopes", policy.fingerprint), {})
    pending = {
        path: fact for path in unique_paths
        if (fact := facts.get(path)) is not None and (path, fact[0]) not in scopes
    }
    if pending:
        _resolve(root, policy, memo, facts, scopes, pending)
    resolved = {
        path: found for path in unique_paths
        if (fact := facts.get(path)) is not None
        and (found := scopes.get((path, fact[0]))) is not None
    }
    if not described:
        for path in pages_beside(root, resolved):
            del resolved[path]
    return resolved


def pages_beside(root: Path, paths: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """The captured Markdown files of `paths` with the stored pages at the names of a page that describes them.

    A file with none is absent. Read in the request's pinned snapshot.
    """
    from ..vault_store import read

    places = {path: membership.page_places(path) for path in paths if membership.is_captured_text(path)}
    if not places:
        return {}
    with read.snapshot(root) as snapshot:
        held = snapshot.page_hashes(dict.fromkeys(place for named in places.values() for place in named))
    return {path: found for path, named in places.items() if (found := tuple(place for place in named if place in held))}


def proven_simple(root: Path, paths: list[str], *, described: bool = False) -> dict[str, str]:
    """The paths whose current facts prove a simple page (`simple_page`), with the hash of the bytes
    that the facts describe, in the request's pinned snapshot. Empty outside a store request.
    `described` is as in `scopes_many`."""
    from ..vault_store import read

    memo = read.request_memo(root)
    if memo is None:
        return {}
    facts = _facts(root, memo, dict.fromkeys(paths))
    found = {path: fact[0] for path in paths if (fact := facts.get(path)) is not None}
    if not described:
        for path in pages_beside(root, found):
            del found[path]
    return found


def _facts(root: Path, memo: dict, unique_paths: dict[str, None]) -> dict:
    """The request's facts by path: `(sha256, subject text, size)` for a proven simple page, else None."""
    from ..vault_store import read

    facts = memo.setdefault((__name__, "facts"), {})
    wanted = [path for path in unique_paths if path not in facts]
    if wanted:
        pages = read.owned_as_pages(root, wanted)
        with read.snapshot(root) as snapshot:
            conn = snapshot.connection
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'page_admission' AND type = 'table'").fetchone() is None:
                facts.update(dict.fromkeys(wanted))
            else:
                for start in range(0, len(wanted), read.KEYS_PER_QUERY):
                    chunk = wanted[start:start + read.KEYS_PER_QUERY]
                    facts.update(dict.fromkeys(chunk))
                    # The governance kernel reads the facts whole, through trusted views (D9).
                    facts_src = trusted_views.source(conn, "page_admission")
                    meta_src = trusted_views.source(conn, "store_pages_meta")
                    for path, sha256, version, simple, raw, size in conn.execute(
                        "SELECT f.path, f.sha256, f.facts_version, f.simple, f.subject, p.size "
                        f"FROM {facts_src} f JOIN {meta_src} p "
                        "ON p.path = f.path AND p.sha256 = f.sha256 "
                        "WHERE f.path IN (SELECT value FROM json_each(?))", (json.dumps(chunk),),
                    ):
                        if version == FACTS_VERSION and simple and pages[path]:
                            facts[path] = (sha256, raw, size)  # decoded only on a miss of the scope-set memo
    return facts


def evidence(root: Path, path: str) -> tuple[str, int]:
    """The hash and size that the current batch proved, for the unchanged disclosure receipt."""
    from ..vault_store import read

    sha256, _text, size = read.request_memo(root)[(__name__, "facts")][path]
    return sha256, size

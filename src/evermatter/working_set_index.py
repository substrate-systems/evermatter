"""The activation index: a disposable anchor sidecar over governed structure.

What it is for. `activate_context` accepts a raw turn and has to decide, in
bounded work, which durable anchors that turn is about. Ordinary recall cannot
answer that: it ranks pages by resemblance to a query, and a turn is not a
query. So the compiler needs a small, structural catalogue of the things a turn
can be *about* — entities and their aliases, hubs, the `Products/` and
`Systems/` pages that name resources, active Planning items, Records collection
manifests and their `claims`, and the project keys — with the alias and lexical
terms that let a turn reach them.

What it is NOT. It is never authoritative and never enters an ordinary recall
lane: every row is derived from the vault and the vault alone, and deleting the
file costs nothing but a rebuild. Nothing here is generated: a signature is the
page's own title, lede and headline section names, or a manifest's own field
names and claims. The constitution forbids a server-side generative model, and
there is none in this file.

Conventions mirrored from `embedding_index.py`, deliberately and for the same
reasons: a `meta(key, value)` write-generation token bumped inside the write
transaction (WAL commits do not move the file's mtime, so mtime-keyed
invalidation both spuriously misses and goes stale), a copy-on-write in-process
row cache keyed on that token, and a scoped wipe when the schema version on
disk is not the one this binary writes.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import operator
import os
import re
import sqlite3
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import (
    find_corpus,
    foreground_priority,
    freshness,
    memory_refs,
    note_types,
    page_lineage,
    request_budget,
    sidecar_store,
    source_corrections,
    vault,
)
from .collection_store.preview import (
    QUERY_RECEIPT_BOUNDARY,
    bound_writer,
    canonical_read,
    selected_writer,
)
from .kbdir import (
    managed_root,
    managed_root_parts,
    managed_split,
    managed_splitter,
    managed_state,
    outside_managed_root,
)
from .state_paths import vault_state_dir

log = logging.getLogger(__name__)

#: Schema version of the sidecar this binary writes. A mismatch wipes.
#: v2 added `page_names`: an index without it cannot tell a dangling wikilink
#: from an unresolved one, so it must rebuild rather than answer from silence.
#: v3 keyed it on `(name, path)`: one row per name dropped every page but one
#: whose stem normalised the same way, leaving the loser undecided.
#: v4 added frontmatter `aliases` to the indexed spellings: `[[Dossier]]` is a
#: working vault link, so a name map without it left an alias-spelled reference
#: unresolvable and therefore undecidable.
#: v5 (`make-anchor-resolution-sound`) added the title/alias term->anchor-count
#: table `rare_term` rarity is measured against, and derived short names (a
#: title's leading name before a trailing parenthetical or dash qualifier) as
#: aliases while unique in the catalogue: an index without either cannot tell a
#: rare word from a common one or resolve a natural short reference at all.
#: v6 (same change, independent review round 3) corrects what v5 actually
#: computed: the term-count table and the derived-name gates now cover every
#: anchor kind (not pages alone) and respect the `MAX_ANCHORS` cap
#: consistently, and a derived name is validated (no filename-like, digits-
#: only, stopwords-only, four-or-more-word, or under-three-character lead). A
#: v5 sidecar's stored aliases and counts were computed by the pre-fix rules
#: and would otherwise survive unrebuilt until an unrelated vault edit.
#: v7 (task 4a, found after merge) replaced the ASCII-only `[a-z0-9]`
#: tokeniser with a Unicode-aware one: a term is now a maximal run of
#: letters, digits and combining marks in any script, not just basic Latin.
#: `normalize()` — the one fold site every lexical comparison key in this
#: module shares, including `resolve_names`'s egress-guard lookups — folds
#: a typographic apostrophe (`’`) and a typographic or non-breaking hyphen
#: to the plain one, drops a soft hyphen, and a derived short name is no
#: longer admitted when it CONTAINS A WORD longer than 48 code points (not
#: when the joined name is — three ordinary compound words are still a
#: name). A v6 sidecar's title/alias
#: terms, derived short names and term->anchor counts were all computed by
#: the fragmenting, non-Latin-blind, quote- and hyphen-splitting rule (an
#: accented word split into fragments, a non-Latin script produced no terms
#: at all, "i'd" and "i’d" tokenised as different words, "well-known" and
#: "well‑known" did too) and must rebuild rather than answer from those
#: stale rows.
#: v8 (fix/activation-competing-senses, correction round 1) added words to
#: `STOPWORDS`: "let" (C1) and the closed-class function words C3 added
#: (before/after/into/etc. — see that commit for the full list).
#: `derived_short_name`'s stopwords-only rejection reads `STOPWORDS`
#: directly and runs at index-build time (`_finalize_anchor_aliases`), so a
#: v7 sidecar's derived short names were computed against the SMALLER word
#: list and would otherwise survive unrebuilt: a title whose leading name is
#: now entirely closed-class words (implausible for "let" alone, more
#: plausible once C3's larger list lands) would keep a derived alias a fresh
#: build would refuse to derive. `term_anchor_counts` is unaffected —
#: `_title_alias_term_owners` never filters by `STOPWORDS` — but the bump
#: covers both commits in this round since C3 needs one for the SAME table
#: and a schema version is an all-or-nothing per-round bump, not a per-word
#: one.
#: v9 (step 4, T7): signature vectors are stored with the digest of the
#: signature they embed, and the sidecar records the encoder fingerprint they
#: were made with (`index_meta`). A v8 sidecar's vectors name no encoder, so
#: they are wiped rather than read under whatever encoder is resident now.
#: v10 (`make-activation-conventions-vault-owned`) added the `meta` row
#: `conventions_hash`, over the vault's EFFECTIVE activation-conventions
#: registry (never the override file's bytes): anchor membership, the skip
#: list and the stopword/rarity threshold moved from module constants to
#: that registry, so an older sidecar's anchors, aliases and term counts were
#: computed under rules this build no longer reads and must rebuild — this
#: bump is the one-time migration; a later conventions EDIT rebuilds again
#: through the `conventions_hash` mismatch check alone, with no further
#: `SCHEMA_VERSION` bump.
#: v10 (close-memory-loop step 5) reads a page's `learned_aliases` into its
#: activation aliases and stores `learned_alias_rejected` in `index_meta`: an
#: older sidecar holds no learned names and must rebuild once to read them.
#: v11 (close-memory-loop, activation quality) stores an entity page's own
#: `entity_type` in `anchor_entity_types`, the index field the context-activation
#: spec names: the resolver asks whether a bare shared name belongs to people.
#: v12 (close-memory-loop, standing precedent) records an anchor's inbound
#: wikilinks past `MAX_LINKS_PER_ANCHOR` under their own relation
#: (`OVERFLOW_RELATION`, never part of `neighbourhood`) and a project's
#: declared standing page under `STANDING_RELATION`: an older sidecar holds
#: neither and must rebuild once.
#: v13 anchors the collections whose rows live in the collection store, which
#: a build on the service's own thread used to leave out: an older sidecar
#: lacks them and must rebuild once.
#: v14 (`resolve-kinship-in-recall`) stores an entity page's own `relationship`
#: value, folded, in `anchor_relationships`: recall maps it to a role per
#: request, so an older sidecar holds no value and must rebuild once.
#: v15 (`fix/recall-plan-anchor-row-release`) stores the canonical row ref of a plan anchor whose row lives in the
#: collection store in `anchor_rows`: recall releases that anchor through the store's row decision, so an older
#: sidecar holds no identity and must rebuild once.
#: v16 refreshes project membership even when the page bytes have not changed.
#: v17 names a plan anchor by its collection and the item's own key instead of its title, and signs it with the item's
#: version: in an older sidecar two items that differ only in capitals are one, and a recall that trails the index
#: leaves out each item with a page of its own, so it must rebuild once.
SCHEMA_VERSION = 17
SIDECAR_NAME = ".working-set.sqlite"
DISABLE_ENV = "EVERMATTER_DISABLE_WORKING_SET"
_TRUE = frozenset({"1", "true", "yes", "on"})

#: Anchor kinds, in resolution-priority order. `entity` is the referents stage's
#: kind; the other five are what this change generalises it to.
ANCHOR_KINDS: tuple[str, ...] = (
    "entity",
    "resource",
    "hub",
    "collection",
    "plan",
    "project",
)
#: The kind of an anchor that names one Planning item.
PLAN_ANCHOR_KIND = "plan"  # nosemgrep: ep-word-literal -- a closed anchor kind that ANCHOR_KINDS declares
#: The kind of an anchor that the project registry declares. It has no page of its own.
PROJECT_ANCHOR_KIND = "project"
#: The kind of an anchor that names one thing: the referents stage's kind.
ENTITY_ANCHOR_KIND = "entity"  # nosemgrep: ep-word-literal -- a closed anchor kind that ANCHOR_KINDS declares

#: Caps. The index is a catalogue of *anchors*, not of notes: a vault with more
#: hubs than this has a structure problem the index should not paper over, and
#: the bound is what keeps a cold build inside an unmanaged request budget.
MAX_ANCHORS = 2000
#: Signatures an inline (request-thread) index update may encode, with an
#: already resident encoder. A background pass has no bound. The rest stay
#: vectorless until a later pass, which costs them `vector_band`, not a request.
INLINE_VECTOR_ENCODE_LIMIT = 64
MAX_PLAN_ITEMS = 200
#: Items that one read of a plan asks for. A reply holds 64 KiB, about this many with the fields below.
PLAN_PAGE_ITEMS = 50
# nosemgrep: ep-word-set -- the Planning core fields that `_plan_candidate` reads
PLAN_ANCHOR_FIELDS = ("title", "kind", "tags", "status", "lifecycle")
#: Changed pages that one request reads again while an index or a map trails the vault. Each costs one page read.
READ_AGAIN_MAX = 32
MAX_LINKS_PER_ANCHOR = 40
#: Inbound wikilinks kept past `MAX_LINKS_PER_ANCHOR`, under a relation of
#: their own. They corroborate nothing (`AnchorRow.neighbourhood` leaves them
#: out, so resolution reads exactly what it always did); they only say which
#: pages link to an anchor, so a heavily linked entity's own conclusion pages
#: are still findable.
MAX_OVERFLOW_LINKS_PER_ANCHOR = 200
OVERFLOW_RELATION = "wikilink_overflow"
#: A project anchor's edge to the one page the project declares standing
#: (frontmatter `standing: true` on a page of that project).
STANDING_RELATION = "project_standing"
_LINKED_BY_RELATIONS = frozenset({"wikilink", OVERFLOW_RELATION})
_NON_NEIGHBOUR_RELATIONS = frozenset({OVERFLOW_RELATION, STANDING_RELATION})
SIGNATURE_MAX_CHARS = 600
LEDE_MAX_CHARS = 240

_NAVIGATION_BASENAMES = frozenset({"index.md", "log.md", "readme.md"})


def is_navigation_page(path: str | Path) -> bool:
    """Whether a page is a navigation page, which never becomes an anchor."""
    return Path(path).name.casefold() in _NAVIGATION_BASENAMES


#: Knowledge-base folders holding immutable raw material rather than anchors.
#: Kept as the literal shipped-equivalence pin (`make-activation-conventions-
#: vault-owned` tests compare it against `vault.APPEND_ONLY_KB_SUBPATHS`); the
#: WALK itself now excludes what `vault.in_append_only_tree` matches, which is
#: the product's own definition of the same two trees, not this copy.
_RAW_MATERIAL_FOLDERS = frozenset({"Sources", "Evidence"})
#: Governance trees: operational state the product itself defines
#: (`find_corpus.EXCLUDED_DIR_NAMES`, `vault.VAULT_SCAN_SKIP_DIRS`), never an
#: anchor whatever its tags or type, and never a vault-configurable skip
#: folder — an owner cannot re-admit these by editing the conventions
#: override. Deliberately not `_archive`: an archived anchor stays walked and
#: resolvable, ranked down by lifecycle.
_GOVERNANCE_TREES = frozenset({"_Schema", "_Governance", "_Adoption"})
#: The index's OWN skip list, now the shipped default of the vault-owned
#: `anchors.skip_folders` convention (kept as the literal shipped-equivalence
#: pin; the walk itself reads the effective conventions' skip folders).
_SKIP_DIR_NAMES = frozenset({"_trash", "_attachments", "_Staging", "Templates"})
_WIKILINK = re.compile(r"\[\[([^\]|\n]+)(?:\|[^\]\n]*)?\]\]")
# A title is words with spaces between them, or one space character when the line has nothing else.
_HEADING = re.compile(r"^#{2,3}\s+(\S+(?:[^\S\n]+\S+)*|[^\S\n])\s*$", re.MULTILINE)

#: The FAST PATH: basic-Latin terms only. Kept byte-for-byte as it always
#: was — every ASCII turn and title must tokenise exactly as it did before
#: task 4a — and used only when the whole normalised string `.isascii()`.
#: Non-ASCII text (a turn or a title with even one letter outside basic
#: Latin) instead goes through `_unicode_tokens`, below. Its `’` is now
#: unreachable — `normalize()` folds it to `'` before this pattern ever
#: runs — and is kept anyway so the pattern itself stays byte-identical to
#: the original regex, never separately maintained.
_TOKEN = re.compile(r"[a-z0-9][a-z0-9'’\-]*")

#: The typographic (curly) right single quote. `normalize()` folds it to the
#: plain ASCII apostrophe, so "i'd" and "i’d" are the same word EVERYWHERE a
#: working-set comparison key is built from `normalize()` — a turn's tokens
#: (via `tokens_of`), an anchor's title and stored aliases, a derived short
#: name, a wikilink spelling. NFKC does not fold it on its own (both are
#: valid, distinct codepoints to Unicode), and folding it in only one of
#: those call sites (`tokens_of` alone, say) would leave a title or alias
#: AUTHORED with the typographic quote unable to ever earn `exact_alias`:
#: the turn's side and the anchor's side would each be folding, or not,
#: independently, on the exact defect this constant exists to close.
_TYPOGRAPHIC_APOSTROPHE = "’"

#: HYPHEN (U+2010) and SOFT HYPHEN (U+00AD), folded/dropped by `normalize()`
#: for the same reason as the apostrophe above: both sides of a comparison
#: must agree. NFKC already maps NON-BREAKING HYPHEN (U+2011) to U+2010, so
#: folding U+2010 alone covers both. En dash and em dash are deliberately
#: NOT folded here: a title uses one of those, not a hyphen, as its
#: qualifier separator (`derived_short_name`'s `_TRAILING_DASH`), and
#: folding them would make a qualifier separator indistinguishable from a
#: hyphenated word.
_TYPOGRAPHIC_HYPHEN = "‐"
_SOFT_HYPHEN = "­"

#: Continuation punctuation a term may carry after its first character — an
#: apostrophe or a hyphen — mirroring the fast path's `[a-z0-9'’\-]*` tail so
#: a term built by either path reads the same shape. No `’` here: by the
#: time text reaches this scanner, `tokens_of` has already folded it to `'`.
_TOKEN_JOINERS = frozenset({"'", "-"})


def _is_term_start(category: str) -> bool:
    """A term's first character: a letter or a number, never a mark or a
    punctuation mark — a combining mark has no base of its own to start a
    term with, per the spec's "the first character must be a letter or a
    number"."""
    return category[0] in ("L", "N")


def _is_term_continuation(category: str) -> bool:
    """A term's later characters: a letter, a number, or a combining mark.

    `\\w` is not a substitute for this: it excludes spacing combining marks,
    so a Devanagari vowel sign would still split its base letter from the
    rest of the word even under `\\w`.
    """
    return category[0] in ("L", "N", "M")


def _unicode_tokens(text: str) -> tuple[str, ...]:
    """The SLOW PATH: an explicit maximal-run scanner over
    `unicodedata.category`, for text the ASCII fast path cannot handle.

    Python's `re` module has no `\\p{L}` / `\\p{M}` Unicode property classes
    — that needs the third-party `regex` package, which this project does
    not depend on — so a term (the spec's "maximal run of letters, digits
    and combining marks in any script") is scanned character by character
    instead. Called only from `tokens_of`, and only for text that already
    failed `str.isascii()`.
    """
    tokens: list[str] = []
    current: list[str] = []
    for character in text:
        category = unicodedata.category(character)
        if current:
            if _is_term_continuation(category) or character in _TOKEN_JOINERS:
                current.append(character)
                continue
            tokens.append("".join(current))
            current = []
        if _is_term_start(category):
            current.append(character)
    if current:
        tokens.append("".join(current))
    return tuple(tokens)


def disabled() -> bool:
    """True when the kill switch forbids opening or creating the sidecar."""
    return os.environ.get(DISABLE_ENV, "").strip().casefold() in _TRUE


def sidecar_path(vault_root: Path) -> Path:
    """Where one vault's activation sidecar lives — machine-local, never in the vault."""
    return vault_state_dir(Path(vault_root)) / SIDECAR_NAME


def read_token(vault_root: Path) -> tuple[int, int, int] | None:
    """The sidecar's token read without preparing the index, or None when no sidecar can be read.

    For a step that runs after its request opened the index: `WorkingSetIndex.token()` prepares the
    schema and compares the registries again on each new instance, which costs more than the read.
    """
    if disabled():
        return None
    path = sidecar_path(Path(vault_root))
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(path, timeout=5.0)
    except sqlite3.Error:
        return None
    try:
        return sidecar_store.read_meta_token(conn)
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def normalize(value: object) -> str:
    """NFKC + casefold + the typographic-apostrophe and -hyphen folds: the
    ONE normalisation every LEXICAL comparison key in this module shares.

    This is the single fold site (correction round, task 4a): every caller
    that builds a comparison key from an anchor's title or stored aliases,
    a turn's tokens, a derived short name, or a wikilink spelling goes
    through this function, so a typographic apostrophe or hyphen reads as
    the plain one on BOTH sides of every comparison, not just the turn's.
    Folding an apostrophe only where a turn is tokenised once left a title
    or alias itself AUTHORED with a typographic apostrophe unable to ever
    earn `exact_alias` — and the egress guard relies on this exact function
    too (`governance/egress._resolved_prose_names`, `working_set_index.
    resolve_names`), so a title and a prose wikilink naming it disagreeing
    on apostrophe or hyphen style once let a withheld page's own unit be
    served in full: the folds have to live here, not in a caller.

    "Every lexical comparison key in this module" is deliberately narrower
    than "every working-set comparison key": `collection_claims.
    normalize_text` and `structure_promotion._terms` (used for
    `claims_match` and Records current-state routing) keep their own,
    separate term splitter (`text_scripts.comparison_words`) and do not
    call this function.

    Locale-specific case rules are never applied: `str.casefold()` treats a
    Turkish dotted capital İ and a plain I as different letters, which is
    the correct behaviour for a vault with no locale of its own to assume.
    """
    return (
        unicodedata.normalize("NFKC", str(value))
        .strip()
        .casefold()
        .replace(_TYPOGRAPHIC_APOSTROPHE, "'")
        .replace(_TYPOGRAPHIC_HYPHEN, "-")
        .replace(_SOFT_HYPHEN, "")
    )


def tokens_of(text: str) -> tuple[str, ...]:
    """NFKC-casefolded word tokens in reading order, repetitions kept.

    Order and repetition matter to anything that slides a window over a turn:
    dropping the second `initiative` of "Alpha Initiative and Beta Initiative"
    destroys the phrase "beta initiative" entirely. Callers that want a term SET
    use `terms_of`.

    A term is a maximal run of letters, digits and combining marks in any
    script, which may carry an apostrophe or a hyphen after its first
    character; the first character itself must be a letter or a number.
    `normalize()` already folds a typographic apostrophe to the plain one
    (the single fold site — see its docstring), so "i'd" and "i’d" tokenise
    identically without this function doing anything of its own for it.
    Basic Latin text (once normalised) takes the FAST PATH — the original
    compiled regex, unchanged, so ASCII tokenisation is byte-identical to
    before task 4a; anything else takes the explicit Unicode scanner in
    `_unicode_tokens`, because a non-Latin letter must never split a word
    and a script the basic Latin alphabet does not cover must still yield
    terms.
    """
    normalized = normalize(text)
    if normalized.isascii():
        return tuple(match.group(0) for match in _TOKEN.finditer(normalized))
    return _unicode_tokens(normalized)


def terms_of(text: str) -> tuple[str, ...]:
    """Deterministic lexical terms: NFKC-casefolded word tokens, deduplicated."""
    return tuple(dict.fromkeys(tokens_of(text)))


#: What may sit just before a reference: whitespace, the start of the turn,
#: or one of these (brackets, quotes, backticks, markdown emphasis, `=`, `,`).
_OPENERS = "([{<\"'`=*_,\u2018\u2019\u201c\u201d"
#: What may follow a reference without being part of it.
_CLOSERS = ".,;:!?)]}>\"'`*_\u2018\u2019\u201c\u201d"
#: A character a reference never contains: whitespace, quotes, backticks,
#: brackets, angle brackets and commas.
_REFERENCE_CHAR = r"""[^\s"'`<>()\[\]{},\u2018\u2019\u201c\u201d]"""
_STARTS_A_REFERENCE = r"(?<![^\s" + re.escape(_OPENERS) + r"])"
#: A URL with a scheme, anywhere in the turn.
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://" + _REFERENCE_CHAR + "*")
#: A short list of top-level domains, lowercase as hosts are written. A dotted
#: name before a slash is a host only with one of these, a `www.` or a port:
#: `Node.js/React` and `ASP.NET/Core` are prose.
_HOST_TLDS = "com|org|net|io|dev|ai|app|co|uk|de|eu|info|me|sh|so|gg|xyz"
#: A filesystem root: `/`, `\`, `~`, a drive letter or an environment variable.
_PATH_ROOT = r"(?:~|[A-Za-z]:|\$\{\w+\}|\$\w+|%\w+%)?[\\/]"
#: The start of a reference that names its own place: a URL without a scheme
#: (`host.tld/...`), an scp-style remote (`user@host:...`), or a path from a
#: root (`_PATH_ROOT`).
_ROOTED = (
    r"(?:www\.(?:[A-Za-z0-9-]+\.)*[A-Za-z0-9-]+(?::\d+)?"
    r"|(?:[A-Za-z0-9-]+\.)+[A-Za-z0-9-]+:\d+"
    r"|(?:[A-Za-z0-9-]+\.)+(?:" + _HOST_TLDS + r"))/"
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)*:"
    r"|" + _PATH_ROOT
)
#: A path relative to the current place, which keeps its final segment.
_DOT_RELATIVE = r"\.\.?[\\/]"
_REFERENCE_START = r"(?:(?P<rooted>" + _ROOTED + r")|(?P<relative>" + _DOT_RELATIVE + r"))"
_REFERENCE = re.compile(_STARTS_A_REFERENCE + _REFERENCE_START + _REFERENCE_CHAR + "*")
_QUOTED_REFERENCE = re.compile(_REFERENCE_START)
_SEPARATORS = re.compile(r"[\\/]")
#: One path segment with no space, separator, quote, bracket or comma in it.
_SEGMENT = r"""[^\s"'`<>()\[\]{},\\/\u2018\u2019\u201c\u201d]+"""
#: A slash run with no root: segments up to a final one, which may be empty.
_SLASH_RUN = re.compile(_STARTS_A_REFERENCE + r"(?:" + _SEGMENT + r"[\\/])+" + _REFERENCE_CHAR + "*")
#: What may come before the indexed folder in a path into it: `./`, `../`, or a
#: root and the folders after it, none with a space (`/srv/vault/`, `C:\example\`).
_VAULT_PATH_PREFIX = r"(?:" + _DOT_RELATIVE + r"|" + _PATH_ROOT + r"(?:" + _SEGMENT + r"[\\/])*)"
_FILE_EXTENSION = re.compile(r"[^.]\.[A-Za-z0-9]{1,8}$")


@functools.lru_cache(maxsize=4)
def _vault_path(kb: str) -> re.Pattern[str]:
    """A path into the indexed folder (`kb_dirname`), up to a file name with
    an extension, read as one reference even with spaces in its segments. A
    root before the folder (`/srv/vault/<managed root>/...`) is part of it."""
    return re.compile(
        _STARTS_A_REFERENCE
        + _VAULT_PATH_PREFIX
        + "?"
        + re.escape(kb)
        + r"""[\\/][^\n"'`<>()\[\]{}\u2018\u2019\u201c\u201d]*?[^.\s\\/]\.[A-Za-z0-9]{1,8}"""
        + r"(?=[" + re.escape(_CLOSERS) + r"]*(?:\s|$))"
    )


def _final_segment(reference: str) -> str:
    return _SEPARATORS.split(reference.rstrip("\\/"))[-1]


def _names_a_file(reference: str) -> bool:
    """Is this unrooted slash run a path? Only when it ends in a file name:
    `records/staging/prod` and `and/or` are prose."""
    return bool(_FILE_EXTENSION.search(_final_segment(reference)))


def _kept_words(reference: str, *, relative: bool) -> str:
    """What a reference keeps of itself as words: a relative path its final
    segment, anything else nothing."""
    return _final_segment(reference) if relative else ""


def _quoted_spans(text: str) -> Iterable[tuple[int, int]]:
    """Read nonempty quoted path spans without rescanning a missing closer."""
    # These delimiters define path quoting; dialogue and code spans have other rules.
    pairs = {"`": "`", '"': '"', "“": "”", "‘": "’"}
    unclosed: set[str] = set()
    line_end = text.find("\n")
    if line_end < 0:
        line_end = len(text)
    index = 0
    while index < len(text):
        if index == line_end:
            unclosed.clear()
            line_end = text.find("\n", index + 1)
            if line_end < 0:
                line_end = len(text)
        closer = pairs.get(text[index])
        if closer is not None and closer not in unclosed:
            end = text.find(closer, index + 1, line_end)
            if end > index + 1:
                yield index, end + 1
                index = end + 1
                continue
            if end < 0:
                unclosed.add(closer)
        index += 1


def subject_text(turn: str) -> str:
    """The turn with each quoted path or URL removed from its words.

    A path is a reference to a file, not a sentence: read as words,
    `/home/<user>/handoffs/x.md` says `home`, and `home` named a project of
    that name. A rooted path, an environment-variable path, a URL with or
    without a scheme, and an scp-style remote are removed whole. A relative
    path keeps its final segment, so `Projects/<Name>.md` still names the page
    whose title is its file name; its directories are removed. A slash run is a
    relative path when it starts `./` or `../` or ends in a file name, so
    `dev/staging/prod` and `and/or` are prose, and `records/Node.js` loses
    `records`. A path into the indexed folder (`<managed root>/...`), rooted or
    not, is one reference up to its file name, spaces included. So is a quoted or
    backticked span. Any other path with spaces in it is cut at the first
    space: nothing marks where it ends.

    Text with no reference in it is returned as is.
    """

    def trailing(reference: str) -> str:
        return reference[len(reference.rstrip(_CLOSERS)) :]

    text = _URL.sub(lambda match: " " + trailing(match.group(0)), str(turn or ""))

    def quoted(span: str) -> str:
        content = span[1:-1].strip()
        found = _QUOTED_REFERENCE.match(content)
        if found is not None:
            return f" {_kept_words(content, relative=found.group('relative') is not None)} "
        if _SEPARATORS.search(content) and _names_a_file(content):
            return f" {_final_segment(content)} "
        return span

    def reference(match: re.Match[str]) -> str:
        whole = match.group(0)
        tail = trailing(whole)
        core = whole[: len(whole) - len(tail)]
        kept = _kept_words(core, relative=match.group("relative") is not None)
        return f"{kept or ' '}{tail}"

    def slash_run(match: re.Match[str]) -> str:
        whole = match.group(0)
        tail = trailing(whole)
        core = whole[: len(whole) - len(tail)]
        return f"{_final_segment(core)}{tail}" if _names_a_file(core) else whole

    parts: list[str] = []
    cursor = 0
    for start, end in _quoted_spans(text):
        parts.extend((text[cursor:start], quoted(text[start:end])))
        cursor = end
    parts.append(text[cursor:])
    text = "".join(parts)
    # A `root` vault has no wrapper folder for a path in prose to start with.
    for wrapper in managed_root_parts():
        text = _vault_path(wrapper).sub(lambda match: _final_segment(match.group(0)), text)
    return _SLASH_RUN.sub(slash_run, _REFERENCE.sub(reference, text))


#: A shared term this rare in the catalogue's title/alias vocabulary is a weak
#: worded contact on its own account (`working_set_resolve.rare_term`), and a
#: derived short name whose OWN terms are this rare is a genuine identifying
#: name rather than a common topic prefix (see `_derived_name_is_rare`).
#: Lives here, not in `working_set_resolve`, because both the resolver and
#: `_finalize_anchor_aliases` need it and this module has no dependency on
#: the resolver. Shipped default, judged against one vault (design.md: 622 of
#: 650 title terms there name at most three anchors) — moves into the
#: vault-owned conventions registry with `make-activation-conventions-vault-owned`.
RARE_TERM_MAX_ANCHORS = 3


#: A genuine "sibilant stem + `-es`" plural (class -> classes, box -> boxes,
#: alias -> aliases, bus -> buses) checked on the WHOLE word's trailing
#: letters. `fold_plural`'s docstring explains why this is a whole-word check
#: rather than a "stem after removing -es" check, and the one required pair it
#: cannot also satisfy (release/releases).
_SIBILANT_ES_SUFFIXES = ("ses", "xes", "zes", "ches", "shes")


def _fold_plural_once(term: str) -> str:
    if len(term) <= 3:
        return term
    if len(term) > 4 and term.endswith("ies"):
        return term[:-3] + "y"
    if term.endswith(_SIBILANT_ES_SUFFIXES):
        return term[:-2]
    if term.endswith("s") and not term.endswith(("ss", "us", "is")):
        return term[:-1]
    return term


def fold_plural(term: str) -> str:
    """Fold a regular plural to the same canonical spelling as its singular.

    Approximate on purpose: a table of every English exception would be a
    second grammar engine, and the resolver only needs a turn's "posts" and an
    anchor's "post" to land on one canonical form for lexical comparison, not a
    linguistically perfect lemma. `exact_alias` is never folded — it compares
    the turn's own phrases against the anchor's own names verbatim.

    Rules, applied for up to two passes so "aliases" and "alias" meet: never
    fold a word of three characters or fewer; fold `-ies` (longer than four
    characters) to `-y`; strip `-es` only when the word ends `-ses`, `-xes`,
    `-zes`, `-ches` or `-shes` (class, box, alias, bus, process); otherwise
    strip one trailing `s` unless the word ends in `ss`, `us` or `is` (status,
    analysis, class, gas, bus, its, has are none of these three characters or
    fewer, or excluded, and so never change).

    Known residual collisions, accepted rather than hidden: "news"/"new",
    "means"/"mean", "lens"/"len" each fold to a shorter word that is not
    their singular. Two further CLASSES, found while implementing this rule:

    1. A singular ending in a silent `-se` never triggers either rule (no
       trailing `s` alone), while its plural ends in the word-final letters
       `-ses` — indistinguishable BY SUFFIX ALONE from a genuine `-ses`-ending
       plural of an `s`-final singular ("alias" + "es" = "aliases" ends in the
       identical `-ses` shape as "release" + "s" = "releases"). Folding
       `-ses` as that latter, `s`-final-singular shape (this function's
       choice, so "alias"/"aliases" and "class"/"classes" fold correctly,
       which the shipped requirement names explicitly) makes every `-se`
       singular collide with its own plural instead of matching it: release,
       case, base, use, phase, response, database, license, increase,
       purchase, house — none folds together with its plural. No suffix rule
       can satisfy both shapes, because both wordforms produce the same
       trailing letters once pluralised.
    2. A Greek-derived singular ending in `-is` is excluded from the
       trailing-`s`-strip rule on purpose (so "analysis", "basis", "crisis",
       "thesis" stay whole), but its irregular plural ends in `-es` and often
       lands on the `-ses` suffix rule instead: analysis/analyses,
       basis/bases, crisis/crises, thesis/theses — none of these four pairs
       folds together either. A different, unrelated irregularity from (1):
       here the singular is untouched and the PLURAL is stripped as if it
       were an `s`-final singular's `-es` plural.
    """
    folded = term
    for _ in range(2):
        next_folded = _fold_plural_once(folded)
        if next_folded == folded:
            break
        folded = next_folded
    return folded


def fold_possessive(token: str) -> str:
    """Strip a trailing possessive `'s` or a bare trailing `'` from one word
    (fix/activation-competing-senses, R4): "gamma's" and "gamma'" both fold
    to "gamma", so a possessive turn token can reach a plainly-named anchor
    the same way a plural turn token already reaches a singularly-named one
    via `fold_plural`.

    Called on text already through `normalize()`, which already folds a
    typographic apostrophe to the plain ASCII one — this function only ever
    strips a trailing `'s`/`'`, never detects a curly quote of its own.

    Mirrors `fold_plural`'s floor: never folds a token of three characters or
    fewer, so `'s` on a one-letter token ("x's", three characters) is left
    whole rather than stripped down to a bare, meaningless single letter.
    The floor is on the ORIGINAL token's own length, exactly as `fold_plural`
    checks the original term's length rather than the folded result's.
    """
    if len(token) <= 3:
        return token
    if token.endswith("'s"):
        return token[:-2]
    if token.endswith("'"):
        return token[:-1]
    return token


#: Function words, shared with the resolver's lexical comparison
#: (`working_set_resolve` imports this rather than keeping a second copy —
#: doing so would let the two drift, and a derived-name validity check that
#: used a different stopword list than the turn-matching one would not
#: measure "is this a name" against the same vocabulary a turn ever produces).
#: Lives here rather than in `working_set_resolve` because `derived_short_name`
#: needs it too, and this module has no dependency on the resolver.
STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do", "for",
        "from", "how", "i", "i'm", "im", "in", "is", "it", "its", "just", "me", "much",
        "my", "no", "not", "of", "on", "or", "our", "out", "so", "still", "that", "the",
        "their", "them", "then", "there", "these", "they", "this", "to", "up", "was",
        "we", "what", "when", "where", "which", "who", "why", "will", "with", "you",
        "your", "again", "any", "does", "did", "get", "got", "had", "has", "have",
        "left", "like", "make", "many", "more", "most", "need", "now", "one", "only",
        "other", "over", "should", "some", "such", "than", "too", "use", "very",
        "want", "way", "well", "about",
        # Correction round 1, C1: "let" (a hortative auxiliary in its own
        # right, "let's" == "let us") is the one word the possessive-fold
        # BLOCKER's own required red test ("let's ship" must not reach an
        # anchor titled "Let") needs added here -- `fold_possessive("let's")`
        # folds to "let", and the C1 fix only drops a fold that LANDS IN
        # STOPWORDS, so the word itself has to be one.
        "let",
        # Correction round 1, C3 (REQUIRED, measured on a live-shaped vault):
        # this list had almost no prepositions or conjunctions, so a turn
        # sharing only ONE such function word with an anchor's title earned
        # `rare_term` -- "... before the trip" resolving an unrelated plan
        # whose title merely contains "before". CLOSED-CLASS English
        # function words only (prepositions, subordinating conjunctions,
        # modal/auxiliary verb forms, common pronouns) -- never a content
        # word, however common.
        "before", "after", "into", "onto", "during", "while", "between",
        "under", "through", "without", "within", "against", "because", "if",
        "would", "could", "been", "were", "also", "both", "each", "since",
        "until", "upon", "per", "via", "being", "am", "he", "she", "his",
        "her", "us", "shall", "may", "might", "must", "off", "down",
        "across", "toward", "towards", "among", "around",
    }
)

#: A title's leading name before a trailing parenthetical (`Bike (Trek 520,
#: 2019)`) or a dash qualifier (`Bike - Trek 520`, `Bike — Trek 520`). Matched
#: on the title's own casing; normalised by the caller.
_TRAILING_PAREN = re.compile(r"^(?P<name>.+?)\s*\([^()]*\)\s*$")
_TRAILING_DASH = re.compile(r"^(?P<name>.+?)\s+[-–—]\s+\S.*$")


def derived_short_name(title: str, *, stopwords: frozenset[str] = STOPWORDS) -> str | None:
    """The leading name of a title carrying a trailing qualifier, or `None`.

    Structural extraction, not an inference: a title with no such qualifier
    derives nothing. Uniqueness (and rarity) across the anchor set is the
    caller's job (see `_finalize_anchor_aliases`) — this function only ever
    looks at one title, and decides only whether that title's own lead is a
    NAME at all, never whether it is anyone else's.

    `stopwords` defaults to the shipped list; the real build passes the
    vault's EFFECTIVE conventions stopwords (`make-activation-conventions-
    vault-owned`), read once per build and threaded down from
    `_finalize_anchor_aliases` — never re-read here, so every derived-name
    decision in one build is measured against the same list a turn's own
    words are.

    Nothing is derived when the lead: is a filename (contains `.`, or starts
    with `_` — a stray extension or a private note, never a name a turn would
    say); tokenises to nothing, to more than three words, to only stopwords
    (the caller's own list) or to only digits (a bare year is a
    date, not a name); contains a word longer than 48 CODE POINTS (a script
    without word separators caps a "word count" of one at three TOKENS per
    the check above, never at any length, so an unbroken CJK run of a whole
    sentence would otherwise read as a valid "three-or-fewer-word" name —
    but three ordinary compound words, German-length or longer, are still a
    name: the cap is per WORD, not on the joined whole, precisely so a
    lead of long compound words is not refused for the same reason a
    sentence is); or joins to fewer than three code points (a single letter
    or two occupies a name slot it can never fill, since a turn that short
    is dropped by the resolver's own stopword filtering before it could ever
    match). The name itself is the lead's tokens, JOINED BY SINGLE SPACES
    the way the resolver's own tokeniser would read it back — never the raw
    substring — so a multi-space or emoji-led title ("Multi   Spaces -
    qualifier", "🎯 Goal - notes") derives a name a turn can actually
    produce, instead of one that can never match and only occupies a name
    slot.
    """
    stripped = str(title).strip()
    match = _TRAILING_PAREN.match(stripped) or _TRAILING_DASH.match(stripped)
    if match is None:
        return None
    lead = match.group("name").strip()
    if not lead or "." in lead or lead.startswith("_"):
        return None
    tokens = tokens_of(lead)
    if not tokens or len(tokens) > 3:
        return None
    # Per WORD, not on the joined whole (correction round 3): three ordinary
    # compound words ("Ausrüstungsverwaltungssystem Lagerverwaltung
    # Übersicht", 28+15+9 code points, 54 joined) are still a name; only a
    # single unbroken run longer than this — the shape a sentence in a
    # script without word separators takes — is refused.
    if max(len(token) for token in tokens) > 48:
        return None
    if all(token in stopwords for token in tokens):
        return None
    if all(token.isdigit() for token in tokens):
        return None
    # Per-token, not just the joined whole (review round 4, MINOR): "a" + "b"
    # joins to "a b", three characters, past the whole-name floor below, even
    # though neither token is a name fragment; "2026" + "q3" joins to "2026
    # q3" even though "q3" is one letter with a digit stapled on. A token
    # needs at least two LETTERS to be a name fragment at all. (Before task
    # 4a's Unicode-aware tokeniser, an accented word such as "élève" could
    # not stay whole under the old `[a-z0-9]` alphabet and fragmented into
    # single letters here too; `tokens_of` now reads it as one term, so this
    # check no longer needs to catch that case, only the two above.)
    if any(sum(1 for ch in token if ch.isalpha()) < 2 for token in tokens):
        return None
    name = " ".join(tokens)
    return name if len(name) >= 3 else None


class WorkingSetIndexUnavailable(RuntimeError):
    """The sidecar could not be opened or queried.

    Distinct from an empty answer on purpose: a consumer that cannot tell "I
    looked and found nothing" from "I could not look" will eventually treat the
    second as the first.
    """


@dataclass(frozen=True, slots=True)
class AnchorRow:
    """One catalogue row. Categorical and structural throughout — no scores."""

    anchor_id: str
    path: str
    ref: str | None
    title: str
    kind: str
    lifecycle: str
    signature: str
    aliases: tuple[str, ...]
    terms: tuple[str, ...]
    categories: tuple[str, ...]
    links: tuple[tuple[str, str, str], ...]
    #: The subset of `neighbourhood` whose pages are themselves anchors here.
    #: Exposed from the index because only the index knows the anchor set, and
    #: the resolver needs it to tell a shared SENSE from a shared page: a
    #: boilerplate note two hubs both link — reached by an alias or otherwise —
    #: makes them neither complementary nor related.
    anchor_neighbourhood: frozenset[str] = frozenset()
    #: An entity page's own `entity_type`, normalised; empty otherwise.
    entity_type: str = ""
    #: An entity page's own `relationship` value, folded; empty otherwise. Relative to the vault's owner; the
    #: index never maps it to a role, because the registry that does is read per request.
    relationship: str = ""
    #: The canonical row ref (`structured_collections.plan_ref`) of a plan anchor whose row lives in the collection
    #: store and has no page of its own; empty otherwise. `ref` and `anchor_id` keep their shape: this only names
    #: the row whose release decides the anchor.
    row_ref: str = ""
    #: The signature of the page or the manifest that this row was built from (`_Candidate.source_signature`).
    source_signature: str = ""

    @property
    def neighbourhood(self) -> frozenset[str]:
        """Paths this anchor is typed-linked to, in either direction."""
        return frozenset(
            target
            for target, relation, _direction in self.links
            if relation not in _NON_NEIGHBOUR_RELATIONS
        )

    @property
    def linked_by(self) -> frozenset[str]:
        """Pages that link TO this anchor, including those past the link cap."""
        return frozenset(
            target
            for target, relation, direction in self.links
            if direction == "inbound" and relation in _LINKED_BY_RELATIONS
        )

    @property
    def standing(self) -> str:
        """The page this project anchor's project declares standing, or `""`."""
        return next(
            (target for target, relation, _d in self.links if relation == STANDING_RELATION), ""
        )


@dataclass(frozen=True, slots=True)
class _Candidate:
    """An anchor as the walkers produce it, before it reaches sqlite."""

    anchor_id: str
    path: str
    ref: str | None
    title: str
    kind: str
    lifecycle: str
    signature: str
    aliases: tuple[str, ...]
    terms: tuple[str, ...]
    categories: tuple[str, ...]
    source_signature: str
    #: `learned_aliases` entries the index skipped on this page (see
    #: `learned_alias_verdicts`), summed into `index_meta` at write time.
    learned_rejected: int = 0
    entity_type: str = ""
    relationship: str = ""
    row_ref: str = ""


# --------------------------------------------------------------------------- #
# Learned aliases (close-memory-loop step 5)
# --------------------------------------------------------------------------- #

#: The frontmatter list an agent's reasoned, hash-guarded edit writes a learned
#: name to. Kept apart from `aliases`, which are the owner's identity names.
LEARNED_ALIASES_FIELD = "learned_aliases"
MAX_LEARNED_ALIASES = 8
MAX_LEARNED_ALIAS_CHARS = 64
#: A single all-ASCII-letter learned name must be at least this long: the
#: rare-term floor (`working_set_resolve.RARE_TERM_MIN_CHARS`), restated here
#: because this module has no dependency on the resolver.
LEARNED_ALIAS_MIN_CHARS = 3


def learned_alias_verdicts(
    values: object,
    *,
    stopwords: frozenset[str] = STOPWORDS,
    filler: frozenset[str] = frozenset(),
) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    """`(accepted, rejected)` for one page's `learned_aliases` list.

    `accepted` are normalised names, in order. `rejected` pairs each skipped
    entry with its reason. A learned name becomes an `exact_alias` spelling,
    the resolver's strongest evidence, so it must be a NAME: at least one
    token that is neither a stopword nor a shipped referential filler word
    ("the thing" or "it" would resolve every turn containing it), a single
    all-ASCII-letter token at least `LEARNED_ALIAS_MIN_CHARS` long, at most
    `MAX_LEARNED_ALIAS_CHARS` characters, and at most `MAX_LEARNED_ALIASES`
    entries per page. The same rules run at write time for `edit_memory`'s
    warning and at index build, so the two can never disagree.
    """
    if values is None:
        return (), ()
    items = list(values) if isinstance(values, (list, tuple)) else [values]
    accepted: list[str] = []
    rejected: list[tuple[str, str]] = []
    for position, item in enumerate(items):
        text = item.strip() if isinstance(item, str) else ""
        if position >= MAX_LEARNED_ALIASES:
            rejected.append((str(item), f"more than {MAX_LEARNED_ALIASES} entries"))
            continue
        if not text:
            rejected.append((str(item), "not a name"))
            continue
        if len(text) > MAX_LEARNED_ALIAS_CHARS:
            rejected.append((text, f"longer than {MAX_LEARNED_ALIAS_CHARS} characters"))
            continue
        key = normalize(text)
        tokens = tokens_of(key)
        if not any(token not in stopwords and token not in filler for token in tokens):
            rejected.append((text, "only function or filler words"))
            continue
        if (
            len(tokens) == 1
            and tokens[0].isascii()
            and tokens[0].isalpha()
            and len(tokens[0]) < LEARNED_ALIAS_MIN_CHARS
        ):
            rejected.append((text, f"a single word shorter than {LEARNED_ALIAS_MIN_CHARS} letters"))
            continue
        if key not in accepted:
            accepted.append(key)
    return tuple(accepted), tuple(rejected)


# --------------------------------------------------------------------------- #
# Structural extraction (no model, ever)
# --------------------------------------------------------------------------- #


def lede(body: str) -> str:
    """The first authored paragraph that is not a heading, capped.

    Structural extraction: the page's own first sentences, never a summary the
    server produced. Shared with the entity lane, which quotes it verbatim.
    """
    for block in body.split("\n\n"):
        text = " ".join(line.strip() for line in block.strip().splitlines() if line.strip())
        if not text or text.startswith("#") or text.startswith("---"):
            continue
        if text.startswith("- ") or text.startswith("* "):
            text = text.lstrip("-* ").strip()
        if not text:
            continue
        return text[:LEDE_MAX_CHARS]
    return ""


def _sections(body: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for match in _HEADING.finditer(body):
        seen.setdefault(match.group(1).strip(), None)
    return tuple(seen)


def _signature(title: str, body: str, *, owner_path: str = "", extra: Iterable[str] = ()) -> str:
    """Title, lede and headline sections. A signature is shared by every caller,
    so a page body is read withheld: an origin carrier is never its lede."""
    if body:
        from . import provenance

        body = provenance.withheld_prose(body, owner_path=owner_path)
    parts = [title.strip(), lede(body), *_sections(body), *extra]
    return "\n".join(part for part in parts if part)[:SIGNATURE_MAX_CHARS]


def _categories(
    sections: Iterable[str], tags: Iterable[str], *, semantic_registry: Any = None
) -> tuple[str, ...]:
    """A section/tag label's category, from the semantic-language registry.

    The product owns this vocabulary, vault-overridably, in the registry's
    categories and their aliases (the shipped ones are the `categories.yaml`
    pack, whose `heading_labels` add heading-only spellings): a vault that
    heads its sections in another language earns categories once its owner
    adds the aliases there, in the registry they already use for semantic
    units. A registry's result is taken only when its status names a genuine
    match (`core`, `alias`, `extension` or `deprecated`) — never
    `unregistered`, `registry_invalid` or `scope_violation`, each of which
    sets `resolved` to the raw label's own key rather than to nothing, and
    would otherwise inject that key as a fabricated "category" the moment a
    vault's own semantic-language override happened to be broken. An
    excluded label falls back to the shipped core registry, then to a core
    `heading_labels` spelling, so a broken vault override costs no core
    category. `semantic_registry` defaults to the shipped registry with no
    vault override; the real build passes the vault's own effective
    registry, loaded once per build.
    """
    from . import semantic_language_registry

    core = semantic_language_registry.core_registry()
    registry = semantic_registry if semantic_registry is not None else core
    excluded_statuses = frozenset({"unregistered", "registry_invalid", "scope_violation"})

    def matched(source: Any, label: str) -> str | None:
        resolution = source.resolve_category(label)
        if resolution.status in excluded_statuses:
            return None
        return resolution.resolved or None

    found: dict[str, None] = {}
    for label in (*sections, *tags):
        category = (
            matched(registry, label)
            or matched(core, label)
            or semantic_language_registry.core_heading_category(label)
        )
        if category is not None:
            found.setdefault(category, None)
    return tuple(sorted(found))


def _strings(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else ()
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            out.extend(_strings(item))
        return tuple(out)
    text = str(value).strip()
    return (text,) if text else ()


def _page_ref(frontmatter: Mapping[str, Any]) -> str | None:
    identity = memory_refs.read_identity(frontmatter).id
    return memory_refs.memory_ref(identity) if identity else None


# --------------------------------------------------------------------------- #
# Source walkers
# --------------------------------------------------------------------------- #


def _skipped_name(name: str, skip_folders: frozenset[str]) -> bool:
    """The walk's one test of an entry's name: a dot-name, or one of `skip_folders`."""
    return name.startswith(".") or name in skip_folders


def _kb_walk_member(skip_folders: frozenset[str]) -> Callable[[str], bool]:
    """`_walk_kb`'s entry rule for one vault-relative path, judged by the path alone.

    A page that the store holds may have no file yet, so only its path can say whether the walk
    would list it. The managed root is read once, for a loop over a corpus.
    """
    from . import reserved_paths

    under = managed_splitter()
    reserved = find_corpus.reserved_test(reserved_paths)

    def admits(rel: str) -> bool:
        below = under(rel)
        if below is None or not rel.lower().endswith(".md"):
            return False
        parts = below.split("/")
        return (
            not find_corpus.is_sync_conflict_copy(parts[-1])
            and not any(_skipped_name(part, skip_folders) for part in parts)
            and not reserved(below)
        )

    return admits


def _kb_walk_rule(skip_folders: frozenset[str], reserved_paths) -> find_corpus.EntryRule:
    """`_walk_kb`'s entry rule: its own name rule, with the shared reserved and kind tests of `find_corpus.walk_md`."""

    def name(folder: find_corpus.WalkFolder, entry_name: str, directory: bool) -> bool:
        # The managed root's own entries: in a `root` vault, the ones that sit outside it (`kbdir`'s rule).
        if _skipped_name(entry_name, skip_folders) or (folder.top and outside_managed_root(entry_name)):
            return False
        return directory or find_corpus.walk_name_admits(entry_name, directory=False)

    return find_corpus.EntryRule(name, find_corpus.walk_kind, find_corpus.reserved_test(reserved_paths))


def _walk_kb(
    vault_root: Path,
    *,
    skip_folders: frozenset[str] = _SKIP_DIR_NAMES,
    skip: Callable[[str], bool] | None = None,
):
    """Walk the KB tree, skipping dot-directories and `skip_folders` (the
    vault's effective `anchors.skip_folders` convention — case-sensitive,
    exactly as this walk always compared its own skip list).

    It leaves out what `find_corpus.walk_md` leaves out by kind and by the reserved registry: a
    link, a junction, a file with another hard link and a reserved path, and also a sync conflict
    copy. It takes each folder's entries by name and walks from a stack, and that order reaches
    its readers: an anchor keeps its first links in walk order.

    `skip` is asked about each Markdown-named entry, by its path string, before the walk tests it, as
    `find_corpus.walk_md`'s is: the store lists the pages it holds, and their files are left alone."""
    from . import reserved_paths

    root = managed_root(Path(vault_root))
    if not root.is_dir():
        return
    for entry, _info in find_corpus.walk_tree(
        root,
        _kb_walk_rule(skip_folders, reserved_paths),
        skip=skip,
        # By name, as `sorted` orders the names.
        sort_key=operator.attrgetter("name"),
        stacked=True,
    ):
        yield Path(entry.path)


def _source_signature(path: Path, stored: tuple[Any, ...] | None = None) -> str:
    """The page's signature text: its file's mtime and size, or its stored signature when the store
    holds the page (its file may lag, or be absent): its revision and hash."""
    if stored is not None:
        return "store:" + ":".join(str(part) for part in stored)
    try:
        stat = path.stat()
    except OSError:
        return ""
    return f"{int(stat.st_mtime_ns)}:{int(stat.st_size)}"


def _stored_identity(meta: Any) -> tuple[int, str]:
    """What the index signs a page of the store by: its revision and hash.

    Not its time: the projector moves that after a commit without a change-log row, so a patched listing holds the old
    one, and nothing derived here reads it.
    """
    return meta.revision, meta.sha256


def page_signatures(
    vault_root: Path, paths: Iterable[str], *,
    identity: Callable[[Any], tuple[Any, ...]] | None = None,
) -> dict[str, str]:
    """Each page's signature now; empty for a page that the vault no longer has.

    `identity` says what signs a page that the store holds. The index signs it by `_stored_identity`, and the context
    catalogue by the default, `find_corpus._stored_signature`. A signature compares only with one of the same kind. One
    read answers for all those pages, at the request's own snapshot. A page that a file answers for costs one stat.
    """
    from .vault_store import read

    root = Path(vault_root)
    wanted = list(dict.fromkeys(paths))
    served: Mapping[str, bool] = {}
    metas: Mapping[str, Any] = {}
    if wanted and find_corpus.store_serves(root):
        served = read.serves_many(root, wanted)
        with read.snapshot(root) as view:
            metas = view.page_metas(rel for rel in wanted if served[rel])
    signed = identity or find_corpus._stored_signature  # noqa: SLF001 - the store's page signature
    out: dict[str, str] = {}
    for rel in wanted:
        if served.get(rel):
            meta = metas.get(rel)
            out[rel] = "" if meta is None else _source_signature(root / rel, signed(meta))
        else:
            out[rel] = _source_signature(root / rel)
    return out


@dataclass(frozen=True, slots=True)
class _PageEntry:
    """What one walked page contributes to a build, derived from its bytes,
    its path and the walk's context (the KB folder name and the conventions)
    and from nothing else, which is what lets an unchanged page reuse it."""

    #: The page's distinct normalised name spellings, first-seen order.
    spellings: tuple[str, ...]
    links: tuple[str, ...]
    #: Project keys the page is a member of; empty for raw material.
    projects: tuple[str, ...]
    updated: str
    standing: bool
    #: The raw anchor entry `_finalize_anchor_aliases` reads, or None.
    anchor: Mapping[str, Any] | None
    #: The refs of the pages that were merged into this one, while it is live.
    merged: tuple[str, ...] = ()


#: A page whose last change is this recent is re-derived on every walk rather
#: than reused: file times move in coarse ticks (two seconds on FAT), so a
#: same-size rewrite inside the tick that was read keeps its whole stat
#: (git's racy-clean rule).
_RACY_WINDOW_NS = vault.GENERATION_RACY_WINDOW_NS

@dataclass(frozen=True, slots=True)
class _StoreListing:
    """The stored pages that one store-mode walk listed, and the store's change-log point and basis
    read before that listing, so the next walk reads only the pages that commits named since."""

    point: int
    basis: Any
    #: The listed pages, in path order, as `find_corpus.corpus_paths` lists them.
    pages: tuple[Any, ...]


_PAGE_MEMO_LOCK = threading.Lock()
#: vault -> (walk context, rel -> (page key, entry), store listing): the last
#: walk's entries, so an update re-derives only the pages whose key moved, and
#: in store mode the pages it listed. Bounded like the manifest registry: one
#: server serves one vault.
_PAGE_MEMO: OrderedDict[
    str, tuple[Any, dict[str, tuple[tuple[Any, ...], _PageEntry]], _StoreListing | None]
] = OrderedDict()


def _directory_key(
    directory: Path, kb_root: Path, seen: dict[Path, tuple[tuple[int, int], ...] | None]
) -> tuple[tuple[int, int], ...] | None:
    """The `(device, inode)` of every directory from the KB root down to this
    one, unfollowed, or None when one cannot be read.

    Part of a page's key because the governed read refuses a page reached
    through a symlinked directory, and a directory swapped for a link to the
    same tree leaves every file's own stat unchanged.
    """
    if directory in seen:
        return seen[directory]
    try:
        stat = os.lstat(directory)
    except OSError:
        seen[directory] = None
        return None
    own = (stat.st_dev, stat.st_ino)
    if directory == kb_root or directory.parent == directory:
        key: tuple[tuple[int, int], ...] | None = (own,)
    else:
        parent = _directory_key(directory.parent, kb_root, seen)
        key = None if parent is None else (*parent, own)
    seen[directory] = key
    return key


def _page_key(
    path: Path,
    kb_root: Path,
    seen: dict[Path, tuple[tuple[int, int], ...] | None],
    *,
    settled_before: int,
) -> tuple[Any, ...] | None:
    """Everything the page's derivation and its governed read depend on that
    the file system reports without opening it, or None when it cannot, or
    when the page changed at or after `settled_before` (`_RACY_WINDOW_NS`).

    The stat signature every derived index here trusts (`freshness.
    stat_signature`), plus the inode and link count the governed read refuses
    on, plus the directories above it. Unfollowed, as that read is.
    """
    directories = _directory_key(path.parent, kb_root, seen)
    if directories is None:
        return None
    try:
        stat = os.lstat(path)
    except OSError:
        return None
    if max(stat.st_mtime_ns, stat.st_ctime_ns) >= settled_before:
        return None
    return (
        directories,
        freshness.signature_from_stat(stat),
        stat.st_dev,
        stat.st_ino,
        stat.st_nlink,
        stat.st_mode,
    )


def _below_managed_root(rel: str) -> str:
    """`rel` read from the managed root; a path outside it keeps its spelling."""
    below = managed_split(rel)
    return rel if below is None else below


def page_spellings(rel: str, page: Any) -> tuple[str, ...]:
    """Every spelling, normalised, that this vault resolves for the page at `rel`.

    Frontmatter `aliases` belong here for the same reason the title does: `[[Dossier]]` is a working
    link, so an alias IS identity, and a map without it leaves an alias-spelled reference
    unresolvable, which the egress guard reads as "names nothing" and serves. It is also the
    resolver's strongest evidence kind (`exact_alias`), so treating it as weaker here was incoherent.
    """
    frontmatter = page.frontmatter if isinstance(page.frontmatter, dict) else {}
    stem = rel.rpartition("/")[2].removesuffix(".md")
    spellings = (
        rel.removesuffix(".md"),
        _below_managed_root(rel.removesuffix(".md")),
        stem,
        str(frontmatter.get("title") or page.title or stem),
        *_strings(frontmatter.get("aliases")),
    )
    return tuple(dict.fromkeys(key for spelling in spellings if (key := normalize(spelling))))


def _page_entry(
    path: Path,
    rel: str,
    page: Any,
    *,
    conventions: Any,
    filler: frozenset[str],
    stored: freshness.FileSignature | None = None,
) -> _PageEntry:
    """Derive one walked page's `_PageEntry` from its parsed form; `stored` is the signature of a
    page that the store holds."""
    from . import provenance

    frontmatter = page.frontmatter if isinstance(page.frontmatter, dict) else {}
    title = str(frontmatter.get("title") or page.title or path.stem).strip()
    spellings = page_spellings(rel, page)
    # A carrier is attribution, not a link (`provenance.without_carriers`),
    # exactly as in the inbound-link index: its links are never an edge.
    body_links = vault.iter_wikilinks(_WIKILINK, provenance.without_carriers(page.body))
    links = tuple(
        dict.fromkeys(
            normalize(match)
            for match in [found.group(1) for found in body_links]
            + list(_strings(frontmatter.get("relations")))
            + list(_strings(frontmatter.get("links")))
            if normalize(match)
        )
    )
    head = _below_managed_root(rel).split("/", 1)[0]
    projects = (
        tuple(sorted(find_corpus.all_projects(frontmatter)))
        if head not in _RAW_MATERIAL_FOLDERS else ()
    )
    kind = _page_anchor_kind(rel, frontmatter, conventions=conventions)
    anchor: dict[str, Any] | None = None
    if kind is not None and not is_navigation_page(path):
        sections = _sections(page.body)
        tags = _strings(frontmatter.get("tags"))
        # A learned name joins the anchor's activation aliases and never the
        # `names` map above: it changes what a turn activates, not what a
        # wikilink resolves to or what the egress guard matches.
        learned, learned_rejected = learned_alias_verdicts(
            frontmatter.get(LEARNED_ALIASES_FIELD),
            stopwords=conventions.stopwords,
            filler=filler,
        )
        aliases = tuple(
            dict.fromkeys(
                [
                    *(normalize(alias) for alias in _strings(frontmatter.get("aliases"))),
                    *learned,
                ]
            )
        )
        anchor = {
            "anchor_id": rel,
            "path": rel,
            "ref": _page_ref(frontmatter),
            "title": title,
            "kind": kind,
            "lifecycle": normalize(page.status or "active") or "active",
            "aliases": aliases,
            "sections": sections,
            "tags": tags,
            # The signature, not the body: it is all the build reads of the
            # body, and a reused entry must not hold every anchor's prose.
            "signature": _signature(title, page.body, owner_path=rel),
            "source_signature": _source_signature(path, stored),
            "learned_rejected": len(learned_rejected),
            "entity_type": normalize(frontmatter.get("entity_type") or "")
            if kind == "entity"
            else "",
            "relationship": _folded_relationship(frontmatter) if kind == "entity" else "",
        }
    return _PageEntry(
        spellings=spellings,
        links=links,
        projects=projects,
        updated=page.updated,
        standing=frontmatter.get("standing") is True,
        anchor=anchor,
        merged=() if vault.in_excluded_scan_dir(rel) else tuple(
            memory_refs.memory_ref(merged.id) for merged in page_lineage.merged_pages(frontmatter)
        ),
    )


def _walk_context(conventions: Any) -> tuple[Any, Any]:
    """What a page entry is derived under besides its own bytes and path: a walk under another context reuses none."""
    return (managed_state(), conventions)


def _walk_page_entries(
    vault_root: Path,
    *,
    conventions: Any = None,
    reuse: bool = False,
    observed: dict[str, Any] | None = None,
) -> tuple[
    list[dict[str, Any]],
    dict[str, tuple[str, ...]],
    dict[str, list[str]],
    dict[str, list[tuple[str, str, bool]]],
]:
    """Walk the knowledge base once: raw anchor-page entries, wikilink edges,
    a name map, and each project key's member pages.

    `reuse` lets a page whose key (`_page_key`) matches the previous walk's
    keep that walk's entry instead of being read and derived again, so an
    update after a small change costs one unopened stat per page plus the
    changed pages. Every walk, reusing or not, leaves its own entries for the
    next one, except a page that changed within `_RACY_WINDOW_NS` of it. The
    directory walk itself always runs: it decides which pages exist, under
    exactly the rules a full build applies. In store mode the store lists the
    pages it holds, so a page is listed once its commit returns, and a stored
    page's key is its stored signature, not its file's stat.

    The name map is one name to MANY paths: `normalize()` folds case and Unicode
    form, so distinct pages can share a spelling, and collapsing them would hide
    every page but one from both edge resolution and the egress guard.

    Entries are raw dicts, NOT `_Candidate`s: a derived short name (`Bike
    (Trek 520, 2019)` -> `bike`) is only an alias while unique across, AND
    rare within, the FULL held anchor set — pages, Records collections,
    Planning items and project keys together, after the `MAX_ANCHORS` cap —
    and neither can be decided from the page walk alone. `WorkingSetIndex.
    _collect` gathers every kind, applies the cap, and only then calls
    `_finalize_anchor_aliases` over everything that made the cut.

    Project membership (`close-memory-loop` root cause 1: a project anchor
    built with no path and no links carries no material) is read from EVERY
    walked page, not only the ones that become anchors — a project's current
    material is overwhelmingly research notes, patterns, insights and
    failures, none of which are anchors on their own account. Read with
    `find_corpus.all_projects`, the SAME predicate `find_corpus.passes_filters`
    already uses to scope a project's own pages elsewhere: `page.scope` was
    considered and rejected (see `_project_candidates`'s docstring) because it
    is type-gated and does not answer "which project" for every page kind.
    Raw material (`Sources/`, `Evidence/`) is excluded for the same reason it
    is excluded from being an anchor at all: it is evidence ABOUT a project,
    never the project's own current material.

    `conventions` is the vault's effective activation-conventions registry
    (`activation_conventions.Conventions`); `None` (the default, used by every
    caller that has not already loaded one this build) loads it fresh for
    this one vault — a cheap, memoised read, never a second vault walk.

    `observed`, when given, receives what this walk was derived from, for `_BuildInputs`: its
    `context`, the store `listing` it ended on, and whether a page it keeps came from a file the
    store does not own (`unowned`).
    """
    from . import activation_conventions, recall_policy

    if conventions is None:
        conventions = activation_conventions.load_conventions(Path(vault_root)).conventions

    raw: list[dict[str, Any]] = []
    merged: set[str] = set()
    outbound: dict[str, tuple[str, ...]] = {}
    names: dict[str, list[str]] = {}
    project_members: dict[str, list[tuple[str, str, bool]]] = {}
    kb_root = managed_root(Path(vault_root))
    filler = activation_conventions.shipped_conventions().conventions.referential_filler
    context = _walk_context(conventions)
    vault_key = _vault_key(vault_root)
    previous: dict[str, tuple[tuple[Any, ...], _PageEntry]] = {}
    listing: _StoreListing | None = None
    if reuse:
        with _PAGE_MEMO_LOCK:
            held = _PAGE_MEMO.get(vault_key)
        if held is not None and held[0] == context:
            previous, listing = held[1], held[2]
    current: dict[str, tuple[tuple[Any, ...], _PageEntry]] = {}
    directories: dict[Path, tuple[tuple[int, int], ...] | None] = {}
    # Each directory's vault-relative spelling, made once: `relative_to` per
    # page was a third of an unchanged walk's cost.
    folders: dict[Path, str] = {}
    settled_before = time.time_ns() - _RACY_WINDOW_NS
    corpus, listing = _kb_corpus(Path(vault_root), conventions, listing)
    unowned = False
    for rel, path, stored in foreground_priority.yielding_in_bulk(_corpus_items(Path(vault_root), corpus, folders)):
        foreground_priority.check_cancelled()
        # Taken before the read: a change after it moves the key the next walk sees. A stored page
        # keys on its stored identity, which a commit moves whatever its file shows (a revision has
        # no coarse tick, so it needs no racy window).
        key = (
            ("store", *stored)
            if stored is not None
            else _page_key(path, kb_root, directories, settled_before=settled_before)
        )
        held_entry = previous.get(rel)
        if key is not None and held_entry is not None and held_entry[0] == key:
            entry = held_entry[1]
        else:
            if path is None:
                path = Path(vault_root).joinpath(*rel.split("/"))
            if recall_policy.is_structured_only_path(vault_root, rel):
                continue
            page = find_corpus.CACHE.get(path, Path(vault_root))
            if page is None:
                continue
            entry = _page_entry(
                path, rel, page, conventions=conventions, filler=filler, stored=stored
            )
        if key is not None:
            current[rel] = (key, entry)
        # Only a page that reaches here counts: the Records and Planning layer files the store does not
        # own are skipped above, and nothing in them is an input of the build.
        unowned = unowned or stored is None
        for spelling in entry.spellings:
            bucket = names.setdefault(spelling, [])
            if rel not in bucket:
                bucket.append(rel)
        if entry.links:
            outbound[rel] = entry.links
        for project_key in entry.projects:
            project_members.setdefault(project_key, []).append((rel, entry.updated, entry.standing))
        if entry.anchor is not None:
            raw.append(entry.anchor)
        merged.update(entry.merged)
    with _PAGE_MEMO_LOCK:
        _PAGE_MEMO[vault_key] = (context, current, listing)
        _PAGE_MEMO.move_to_end(vault_key)
        while len(_PAGE_MEMO) > MANIFEST_REGISTRY_VAULTS:
            _PAGE_MEMO.popitem(last=False)
    if observed is not None:
        observed.update(context=context, listing=listing, unowned=unowned)
    # The page that a merged page went into answers for it. A live page that holds the id is its own anchor.
    raw = [
        anchor for anchor in raw
        if anchor["ref"] not in merged or not vault.in_excluded_scan_dir(anchor["path"])
    ]
    return raw, outbound, names, project_members


def _kb_corpus(
    vault_root: Path, conventions: Any, held: _StoreListing | None
) -> tuple[Iterable[Path], _StoreListing | None]:
    """The pages the KB walk visits, and the store listing to hold for the next walk.

    In store mode the store lists its pages (their files lag a commit, and may be absent), and the
    walk finds the files it does not own; in file mode this is the walk alone. A held store listing
    is patched from the store's change log, so a walk after a save reads only the pages that
    commits named. It is listed whole when there is none, when what the store reads besides its
    pages moved (`context_catalogue._store_basis`), or when the log cannot name every page since:
    a gap, a migration, a rollback or more rows than one read takes.
    """
    member = _kb_walk_member(conventions.skip_folders)
    #: The path strings of the listed pages' files, which the store owns: the walk drops them by
    #: lookup before it asks the store's own test, which classifies each path again.
    listed: set[str] = set()
    prefix = os.path.join(vault_root, "")

    def disk(*, skip: Callable[[str], bool] | None = None, **walk: Any) -> Iterable[Path]:
        owned = skip if skip is None or not listed else (lambda path: path in listed or skip(path))
        return _walk_kb(vault_root, skip_folders=conventions.skip_folders, skip=owned, **walk)

    if held is not None and find_corpus.store_serves(vault_root):
        patched = _patched_listing(vault_root, held, member)
        if patched is not None:
            listing, revision, _moved = patched
            listed.update(prefix + meta.path.replace("/", os.sep) for meta in listing.pages)
            corpus = find_corpus.StoreCorpus(
                vault_root=vault_root, revision=revision, pages=listing.pages, disk=disk
            )
            return corpus, listing
    from .context_catalogue import (
        _store_point,  # noqa: PLC2701 - the point the context catalogue folds from
    )

    # Read before the listing: a commit in between is named again by the next patch, which reads
    # its pages a second time and leaves them as they are.
    point = _store_point(vault_root)
    # Closed pages stay: the index keeps a row of each page and marks it, and its readers leave such a page out.
    corpus = find_corpus.corpus_paths(vault_root, "kb", disk, member=member, with_closed_pages=True)
    if isinstance(corpus, find_corpus.StoreCorpus):
        listed.update(prefix + meta.path.replace("/", os.sep) for meta in corpus.pages)
    if point is None or not isinstance(corpus, find_corpus.StoreCorpus):
        return corpus, None
    return corpus, _StoreListing(point=point[0], basis=point[1], pages=_held_metas(corpus.pages))


def _held_metas(metas: Iterable[Any]) -> tuple[Any, ...]:
    """`metas` without their frontmatter, which the walk never reads from a listing: a held listing
    keeps only what names and keys each page."""
    return tuple(replace(meta, frontmatter_json=None) for meta in metas)


def _patched_listing(
    vault_root: Path, held: _StoreListing, member: Callable[[str], bool]
) -> tuple[_StoreListing, int, bool] | None:
    """`held` brought to the store as it is now, reading only the pages that commits named since its
    point, with the store revision it was read at and whether any listed page changed; None when the
    change log cannot vouch for that.

    A commit that names no page this walk lists (a collection's rows, a record, a path outside the
    knowledge base) leaves `held.pages` as it is, so it costs the point's advance and nothing else.
    """
    from .collection_store import connection
    from .context_catalogue import (
        _store_basis,  # noqa: PLC2701 - the store basis the context catalogue folds by
    )
    from .vault_store import read

    listed = find_corpus.stored_page_lister("kb", member)
    try:
        with read.snapshot(vault_root) as view:
            if _store_basis(vault_root, view) != held.basis:
                return None
            named = view.pages_changed_since(held.point)
            if named is None:
                return None
            reached, changed = named
            revision = view.revision
            # `held` was listed by this same test under the same walk context (both callers check it), so a
            # page it holds and a commit changed passes `listed` too: no scan of `held.pages` is needed.
            moved = any(map(listed, changed))
            metas = view.page_metas(sorted(changed)) if moved else {}
    except (connection.CollectionStoreError, sqlite3.Error):
        log.debug("activation index could not read the store's change log", exc_info=True)
        return None
    if not moved:
        return _StoreListing(point=reached, basis=held.basis, pages=held.pages), revision, False
    pages = {meta.path: meta for meta in held.pages if meta.path not in changed}
    pages.update((meta.path, meta) for meta in _held_metas(metas.values()) if listed(meta.path))
    # Python orders str by code point, which is the UTF-8 byte order the store's BINARY path order
    # lists in; the walk's order reaches the anchor cap and each anchor's first links.
    ordered = tuple(pages[rel] for rel in sorted(pages))
    return _StoreListing(point=reached, basis=held.basis, pages=ordered), revision, True


def _corpus_items(
    vault_root: Path, corpus: Iterable[Path], folders: dict[Path, str]
) -> Iterator[tuple[str, Path | None, tuple[int, str] | None]]:
    """`corpus` in its order as `(vault-relative path, path, stored identity)`.

    A stored page comes with no path, made only when the page is read again, and with its identity
    (`_stored_identity`), as the page cache keys a stored page. A file comes with its path and no
    identity.
    """
    if isinstance(corpus, find_corpus.StoreCorpus):
        for meta in corpus.pages:
            yield meta.path, None, _stored_identity(meta)
        paths: Iterable[Path] = corpus.other_paths()
    else:
        paths = corpus
    for path in paths:
        folder = folders.get(path.parent)
        if folder is None:
            folder = path.parent.relative_to(vault_root).as_posix()
            # A page at the vault root has no folder in front of its name.
            folder = folders[path.parent] = "" if folder == "." else folder
        yield (f"{folder}/{path.name}" if folder else path.name), path, None


def _title_alias_term_owners(
    entries: Iterable[tuple[str, str, Sequence[str]]],
) -> dict[str, set[str]]:
    """`(anchor_id, title, aliases)` triples -> folded term -> owning anchor ids.

    Title and alias terms ONLY, folded the same way lexical comparison folds a
    turn's terms — never the broader `terms` field (which also folds in
    section names and tags). Shared by the persisted `term_anchor_counts`
    table and the derived-short-name rarity gate below, so both measure
    rarity identically.
    """
    owners: dict[str, set[str]] = {}
    for anchor_id, title, aliases in entries:
        own_terms = frozenset(fold_plural(term) for term in tokens_of(" ".join((title, *aliases))))
        for term in own_terms:
            owners.setdefault(term, set()).add(anchor_id)
    return owners


def _derived_name_is_rare(
    name: str,
    term_owners: Mapping[str, set[str]],
    *,
    rare_term_max_anchors: int = RARE_TERM_MAX_ANCHORS,
) -> bool:
    """Every term of a derived short name must be rare in the AUTHORED
    title/alias vocabulary, not merely textually unique.

    A dash- or parenthetical-qualified title whose leading words are a common
    TOPIC PREFIX — twenty pages titled "Orchard Strategy", "Orchard Roadmap",
    ... plus one titled "Orchard — Agentic Search" — derives "Orchard" as a
    name no other anchor's names literally include, yet the word identifies
    twenty anchors, not one. Measured the same way `rare_term` measures a shared
    turn word's rarity (`rare_term_max_anchors`, the vault's effective
    conventions threshold — defaults to the shipped value), over the SAME
    authored-only counts, so a name is only ever admitted when it is
    genuinely rare by that one shared yardstick.
    """
    terms = frozenset(fold_plural(term) for term in tokens_of(name))
    if not terms:
        return False
    return all(len(term_owners.get(term, ())) <= rare_term_max_anchors for term in terms)


def _finalize_anchor_aliases(
    raw: Sequence[Mapping[str, Any]],
    other_candidates: Sequence[_Candidate] = (),
    *,
    stopwords: frozenset[str] = STOPWORDS,
    rare_term_max_anchors: int = RARE_TERM_MAX_ANCHORS,
    semantic_registry: Any = None,
) -> tuple[list[_Candidate], dict[str, set[str]]]:
    """Build every PAGE anchor's `_Candidate`, adding a derived short name as
    an alias only while BOTH hold: no other anchor's names — title, alias, or
    own derived short name — include it, AND every one of its own terms is
    rare in the authored title/alias vocabulary (`_derived_name_is_rare`).

    `other_candidates` is every non-page anchor ALREADY HELD in the index —
    Records collections, Planning items, project keys, after the
    `MAX_ANCHORS` cap — so a derived page name cannot duplicate a collection's
    own title, and the rarity count it is measured against covers every anchor
    kind, not pages alone. It contributes to `name_owners`/`term_owners` but is
    never itself a candidate for derivation: only a page title carries a
    parenthetical or dash qualifier in the sense this function derives from.

    One pass to collect who owns which name, a second to decide: a name is
    "owned" by more than one anchor either because two anchors are genuinely
    titled or aliased alike, or because two anchors independently derive the
    same short name (a second `Bike (...)` page retires the alias for both).
    Either way the alias is withheld from all of them, never awarded to
    whichever anchor happened to be walked first.

    The rarity gate is measured against `term_owners` — computed here, from
    `raw` and `other_candidates` alone, BEFORE any derived name exists — and
    returned alongside the candidates so the caller can fold it into the
    persisted term-count table unchanged: a derived alias must never be able
    to inflate the very count that gated its own admission, or any other
    anchor's.
    """
    name_owners: dict[str, set[str]] = {}
    for entry in raw:
        for name in (entry["title"], *entry["aliases"]):
            key = normalize(name)
            if key:
                name_owners.setdefault(key, set()).add(entry["anchor_id"])
    for candidate in other_candidates:
        for name in (candidate.title, *candidate.aliases):
            key = normalize(name)
            if key:
                name_owners.setdefault(key, set()).add(candidate.anchor_id)

    term_owners = _title_alias_term_owners(
        (entry["anchor_id"], entry["title"], entry["aliases"]) for entry in raw
    )
    for term, ids in _title_alias_term_owners(
        (c.anchor_id, c.title, c.aliases) for c in other_candidates
    ).items():
        term_owners.setdefault(term, set()).update(ids)

    derived_key_by_anchor: dict[str, str] = {}
    for entry in raw:
        derived = derived_short_name(entry["title"], stopwords=stopwords)
        key = normalize(derived) if derived else ""
        if key:
            derived_key_by_anchor[entry["anchor_id"]] = key
            name_owners.setdefault(key, set()).add(entry["anchor_id"])

    candidates: list[_Candidate] = []
    for entry in raw:
        aliases = tuple(entry["aliases"])
        key = derived_key_by_anchor.get(entry["anchor_id"])
        if (
            key is not None
            and name_owners.get(key) == {entry["anchor_id"]}
            and _derived_name_is_rare(key, term_owners, rare_term_max_anchors=rare_term_max_anchors)
        ):
            aliases = (*aliases, key)
        title = str(entry["title"])
        sections = entry["sections"]
        tags = entry["tags"]
        candidates.append(
            _Candidate(
                anchor_id=entry["anchor_id"],
                path=entry["path"],
                ref=entry["ref"],
                title=title,
                kind=entry["kind"],
                lifecycle=entry["lifecycle"],
                signature=entry["signature"],
                aliases=aliases,
                terms=terms_of(" ".join((title, *aliases, *sections, *tags))),
                categories=_categories(sections, tags, semantic_registry=semantic_registry),
                source_signature=entry["source_signature"],
                learned_rejected=int(entry.get("learned_rejected") or 0),
                entity_type=str(entry.get("entity_type") or ""),
                relationship=str(entry.get("relationship") or ""),
            )
        )
    return candidates, term_owners


def page_anchor_kind(
    rel: str, *, page_type: str | None, tags: Sequence[str], conventions: Any
) -> str | None:
    """`_page_anchor_kind` for a caller that holds a page's stored type and tags, not its frontmatter."""
    return _page_anchor_kind(
        rel, {"type": page_type, "tags": list(tags)}, conventions=conventions
    )


def _folded_relationship(frontmatter: Mapping[str, Any]) -> str:
    """The page's `relationship` value folded like every comparison key, or empty when it is not a string."""
    value = frontmatter.get("relationship")
    return normalize(value) if isinstance(value, str) else ""


def is_entity_page(rel: str, frontmatter: Mapping[str, Any]) -> bool:
    """Whether a vault page is an entity page: under the managed `Entities` folder with an entity-hub type."""
    inside = _below_managed_root(rel)
    return inside.split("/", 1)[0] == "Entities" and note_types.entity_hub(frontmatter.get("type"))


def _page_anchor_kind(
    rel: str, frontmatter: Mapping[str, Any], *, conventions: Any
) -> str | None:
    """Which anchor kind a walked page is, or None when it is not an anchor.

    Deliberately narrow. A note is not an anchor: it is what a lane retrieves
    once an anchor resolves, and admitting every note would turn the catalogue
    into a second copy of the corpus.

    `conventions` (an `activation_conventions.Conventions`) governs `resource`
    and `hub` membership; the one caller (`_walk_page_entries`) loads it once
    per build and passes it here for every page, so the effective registry
    is never re-read per page. `entity` stays keyed on the hardcoded
    `Entities` folder plus a `type` value that `note_types.entity_hub`
    selects — that kind is not configurable through this registry (design.md
    decision 3).
    """
    from . import activation_conventions, vault

    inside = _below_managed_root(rel)
    head = inside.split("/", 1)[0]
    if head == "Entities":
        return "entity" if is_entity_page(rel, frontmatter) else None
    # Append-only raw material (`Sources/`, `Evidence/`) and the governance
    # trees (`_Schema`, `_Governance`, `_Adoption`) are never an anchor,
    # whatever their tags or type — a captured article or a preserved receipt
    # tagged `hub` is evidence ABOUT the world, not a durable anchor of the
    # user's own structure, and a page of the product's own doctrine is
    # operational state, not knowledge. Neither exclusion is configurable
    # through the conventions override.
    if head in _GOVERNANCE_TREES or vault.in_append_only_tree(inside) is not None:
        return None
    directory = inside.rsplit("/", 1)[0] if "/" in inside else ""
    directory_segments = tuple(normalize(segment) for segment in directory.split("/")) if directory else ()
    tags = tuple(normalize(tag) for tag in _strings(frontmatter.get("tags")))
    type_value = normalize(frontmatter.get("type"))
    for kind in ("resource", "hub"):
        if activation_conventions.anchor_membership(
            conventions, kind=kind, directory_segments=directory_segments, tags=tags, type_value=type_value
        ):
            return kind
    return None


def _collection_candidate(manifest: Any, rel: str, source_signature: str) -> _Candidate:
    """The anchor of one Records collection, from its manifest: its title, status, fields and claims."""
    fields = tuple(getattr(getattr(manifest, "schema", None), "fields", {}) or ())
    claims = tuple(
        dict.fromkeys(
            normalize(value)
            for values in (getattr(manifest, "claims", None) or {}).values()
            for value in _strings(values)
        )
    )
    title = str(getattr(manifest, "title", "") or Path(rel).parent.name).strip()
    return _Candidate(
        anchor_id=rel,
        path=rel,
        ref=None,
        title=title,
        kind="collection",
        lifecycle=normalize(getattr(manifest, "lifecycle", "active") or "active"),
        signature=_signature(title, "", extra=(*fields, *claims)),
        aliases=(),
        terms=terms_of(" ".join((title, *fields, *claims))),
        categories=("fact",),
        source_signature=source_signature,
    )


@canonical_read(receipt_boundary=QUERY_RECEIPT_BOUNDARY)
def _collection_candidates(
    vault_root: Path, *, carried: Callable[[Collection[str]], list[_Candidate]] | None = None
) -> tuple[list[_Candidate], list[_Candidate]]:
    """Records manifests (+ their claims) and active Planning items.

    This is the ONE place activation enumerates the vault for collection
    manifests, and it runs off the request path — a background warm or a
    watcher-driven update. What it discovers is held for `_write` to publish
    under the generation that write produces, so a request thread can read the
    manifests instead of sweeping for them again.

    The service runs that pass on a thread that no request binds to its
    collection store, so the store collections are read through the store
    the service serves (`runtime.read_served`): the manifests in one short
    read, and each store Planning collection's items in a read of its own.
    Where the store refuses that read (no admitted writer while it opens,
    after an idle release, or while a peer holds it), the files are read as
    they are, each store collection keeps the anchors this index last built
    for it (`carried`), and the registry keeps the store manifests it last
    published. A store that is rolled back serves no collection, so its
    collections leave recall, as they do without a store. Whenever a build
    could not read collections that a store owns, it says so (`_note_store_unread`),
    and the first request after a writer is admitted builds again. A Planning
    collection of the store whose own query failed keeps its anchors too, and
    is noted (`_note_plans_failed`), so it stays one that the index is behind.
    So does one with an item whose page is not written yet: recall leaves such
    an item out until its page is there.
    """
    from .cli_ops import OpError
    from .collection_store import capability
    from .collection_store import runtime as store_runtime
    from .collection_store.connection import CollectionStoreError

    refused = False
    try:
        discovered, unreachable, manifests = store_runtime.read_served(
            vault_root, lambda: _discovered_manifests(vault_root)
        )
    except (CollectionStoreError, OpError):
        log.debug("activation index: the collection store could not be read now", exc_info=True)
        refused = True
        try:
            discovered, unreachable, manifests = _discovered_manifests(vault_root)
        except (CollectionStoreError, OpError):
            # Ownership itself is unreadable: no collection is anchored, as when discovery fails.
            log.debug("activation index: collection discovery failed", exc_info=True)
            discovered, unreachable, manifests = [], [], None
    if refused and unreachable and manifests is not None:
        held = _held_store_manifests(vault_root, unreachable)
        manifests = None if held is None else (*manifests, *held)
    _note_discovered_manifests(manifests)
    carry = list(unreachable) if refused else []
    unread = bool(unreachable) and not capability.records_summary_disabled(Path(vault_root))
    records: list[_Candidate] = []
    plans: list[_Candidate] = []
    failed: list[str] = []
    for manifest, rel, stored in discovered:
        profile = str(getattr(manifest, "semantic_profile", "") or "")
        if profile == "records":
            records.append(_collection_candidate(manifest, rel, stored or _source_signature(Path(vault_root) / rel)))
        elif profile == "planning":
            if stored is None:
                found = _planning_candidates(vault_root, manifest, rel, lambda work: work())
                plans.extend(found[0] if found is not None else ())
                continue
            try:
                found = _planning_candidates(
                    vault_root, manifest, rel, functools.partial(store_runtime.read_served, vault_root))
                if found is None:
                    carry.append(rel)
                    failed.append(rel)
                    continue
                plans.extend(found[0])
                if not found[1]:
                    failed.append(rel)
            except (CollectionStoreError, OpError):
                log.debug("activation index: a store Planning collection could not be read now", exc_info=True)
                carry.append(rel)
                unread = True
    for candidate in carried(carry) if carried is not None and carry else ():
        (records if candidate.kind == "collection" else plans).append(candidate)
    _note_store_unread(unread)
    _note_plans_failed(failed)
    return records, plans


def _discovered_manifests(
    vault_root: Path,
) -> tuple[list[tuple[Any, str, str | None]], list[str], tuple[Any, ...] | None]:
    """Each discovered manifest with its path and, where the store owns it, its store manifest version (else None);
    the store collections that discovery could not reach in this call, by manifest path; and the manifests found,
    or None when discovery failed."""
    from . import structured_collections
    from .cli_ops import OpError
    from .collection_store.connection import CollectionStoreError

    try:
        manifests, unreadable = structured_collections.discover_collections_with_errors(Path(vault_root))
    except (CollectionStoreError, OpError):
        raise  # the store refused this read: the caller reads the files and carries the store's anchors
    except Exception:  # noqa: BLE001 - an unreadable manifest costs its anchor, not the build
        log.debug("activation index: collection discovery failed", exc_info=True)
        return [], [], None
    unreachable = [row.path for row in unreadable if row.code == structured_collections.STORE_UNAVAILABLE]
    discovered = [
        (manifest, rel, manifest.manifest_version.hash if selected_writer(vault_root, manifest) is not None else None)
        for manifest in manifests
        if (rel := str(getattr(manifest, "path", "") or ""))
    ]
    return discovered, unreachable, tuple(manifests)


def _held_store_manifests(vault_root: Path, paths: Collection[str]) -> tuple[Any, ...] | None:
    """The manifests at `paths` that this process last published for the vault, or None unless it holds them all.

    Store manifests a build could not read keep what the registry last offered for them, so request threads do not
    sweep again while the store is unreadable.
    """
    key = _vault_key(vault_root)
    with _MANIFEST_REGISTRY_LOCK:
        held = _MANIFEST_REGISTRY.get(key)
        latest = held[1][max(held[1])] if held is not None and held[1] else ()
    found = tuple(manifest for manifest in latest if str(getattr(manifest, "path", "") or "") in set(paths))
    return found if {str(manifest.path) for manifest in found} == set(paths) else None


def _planning_candidates(
    vault_root: Path, manifest: Any, rel: str, read: Callable[[Callable[[], Any]], Any],
) -> tuple[list[_Candidate], bool] | None:
    """The anchors of one Planning collection's active items, or None when they could not be read; and whether every
    item that has a page of its own has it in the vault by now.

    `read` runs one short read of the collection. The store's own work waits for each, so no read holds more than a
    page of the items.
    """
    pages = read(functools.partial(_planning_item_pages, vault_root, manifest))
    # Before the items are read, so a page that changes meanwhile leaves its row behind and never ahead.
    signed = page_signatures(vault_root, (page for page in pages.values() if page != rel))
    rows = _planning_rows(vault_root, manifest, rel, read)
    if rows is None:
        return None
    found = read(functools.partial(_plan_candidates, vault_root, manifest, rel, rows, pages, signed))
    return found, all(signed.get(candidate.ref or "", "there") for candidate in found)


def _planning_rows(
    vault_root: Path, manifest: Any, rel: str, read: Callable[[Callable[[], Any]], Any],
) -> list[Any] | None:
    """`MAX_PLAN_ITEMS` active items of a Planning collection at most, or None when they could not be read.

    A finished item stays active until somebody archives it. So where the bound cuts a plan, its open items come first.
    A plan that changes between two reads ends the read: its commit asks for the next pass.
    """
    from . import planning_values

    found = _planning_pages(vault_root, manifest, rel, read)
    if found is None:
        return None
    rows, total = found
    if total <= len(rows):
        return rows
    classes = planning_values.PlanningValues(Path(vault_root), server_side=True)
    if any(classes.planning_class(row.get("status")) not in (None, "open") for row in rows):
        finished = [status for name in planning_values.CLASSES if name != "open"
                    for status in classes.status_values(planning_class=name)]
        still_open = _planning_pages(vault_root, manifest, rel, read, [
            {"column": "status", "op": "nin", "value": finished}])
        if still_open is None:
            return None
        named = {row["plan_id"] for row in still_open[0]}
        rows = [*still_open[0], *(row for row in rows if row["plan_id"] not in named)][:MAX_PLAN_ITEMS]
    log.warning("activation index: recall names the first %d of the %d active items of %s, the open ones before the "
                "finished", len(rows), total, rel)
    return rows


def _planning_pages(
    vault_root: Path, manifest: Any, rel: str, read: Callable[[Callable[[], Any]], Any],
    filters: list[dict[str, Any]] | None = None,
) -> tuple[list[Any], int] | None:
    """The first `MAX_PLAN_ITEMS` active items of a Planning collection that pass `filters`, and how many do; or None
    when they could not be read. An item that no reply can hold ends the list and the count."""
    from . import planning

    columns = [name for name in PLAN_ANCHOR_FIELDS if name in manifest.schema.fields]
    rows: list[Any] = []
    size, after = PLAN_PAGE_ITEMS, None

    def page() -> Any:
        try:
            return planning.query(Path(vault_root), manifest, lifecycle="active", columns=columns, filters=filters,
                                  limit=min(size, MAX_PLAN_ITEMS - len(rows)), continuation=after)
        except Exception as error:  # noqa: BLE001 - a planning lane that cannot read costs its anchors only
            return error  # not raised: what `read` raises says that the store is busy, and nothing of the plan

    while len(rows) < MAX_PLAN_ITEMS:
        found = read(page)
        if getattr(found, "code", "") == "PLAN_RESPONSE_TOO_LARGE":
            if size > 1:
                size //= 2
                continue
            # No later pass reads it either, so it must not count as behind: each recall would ask for a pass.
            log.warning("activation index: an item of %s is more than one reply holds, so recall names neither it "
                        "nor the items after it", rel)
            return rows, len(rows)
        if isinstance(found, Exception):
            log.warning("activation index: planning query failed for %s", rel, exc_info=found)
            return None
        rows.extend(found["rows"])
        after = found["continuation"]
        if after is None:
            return rows, len(rows)
    return rows, found["total_matched"]


def plan_anchor_id(path: str, plan_id: str) -> str:
    """The id of the anchor of one Planning item: its collection's manifest, and the item's own key.

    Not its title: two items can differ only in capitals, and a title changes while the item stays the same.
    """
    return f"plan:{path}#{plan_id}"


def _plan_candidates(
    vault_root: Path, manifest: Any, rel: str, rows: Iterable[Any], item_pages: Mapping[str, str],
    signed: Mapping[str, str],
) -> list[_Candidate]:
    """The anchors of these rows of one Planning collection.

    `item_pages` is the page of each item that has one of its own (`_planning_item_pages`), and `signed` the signature
    of each of them.
    """
    from . import planning_values

    writer = selected_writer(vault_root, manifest)
    signature = manifest.manifest_version.hash if writer is not None else _source_signature(Path(vault_root) / rel)
    classes = planning_values.PlanningValues(Path(vault_root), server_side=True)
    by_page = not find_corpus.store_serves(Path(vault_root))
    out: list[_Candidate] = []
    for row in rows:
        values = row.get("values") if isinstance(row, Mapping) else None
        if not isinstance(values, Mapping):
            values = row if isinstance(row, Mapping) else {}
        title = str(values.get("title") or "").strip()
        if not title:
            continue
        # In a flat row, `path` is a field of the item's own and says nothing about its page.
        item_path = str(row.get("path") or "") if row is not values else ""
        # The item's own page is what the anchor REPORTS (task 6.12): a turn
        # about one intended item is served that item, never the manifest it
        # is filed under. The collection stays the anchor's `path`, its home:
        # items filed together are complementary, and naming the collection
        # still selects every item in it.
        plan_id = str(values.get("plan_id") or "")
        item_page = item_pages.get(plan_id) or None
        # What `_plans_now` compares: the store's version of the item, or in a vault of files the item's own page.
        if by_page and item_page in signed:
            version = signed[item_page]
        else:
            version = row.get("item_version", "") if writer is not None else normalize(title)
        out.append(
            _plan_candidate(
                values, title, classes,
                anchor_id=plan_anchor_id(rel, plan_id),
                path=item_path or rel,
                ref=item_page,
                row_ref=_store_row_ref(manifest, values) if writer is not None and item_page in (None, rel) else "",
                source_signature=f"{signature}:{version}",
            )
        )
    return out


def _plan_candidate(values: Mapping[str, Any], title: str, classes: Any, **identity: Any) -> _Candidate:
    """The anchor of one Planning item, from its values.

    An item that is done or dropped keeps `lifecycle: active` until somebody archives it. Its anchor is archived at
    once, so nothing lists the item as an open plan, and a turn that names it still finds it.
    """
    kind_field = str(values.get("kind") or "").strip()
    tags = _strings(values.get("tags"))
    lifecycle = normalize(values.get("lifecycle") or "active") or "active"
    if classes.planning_class(values.get("status")) not in (None, "open"):
        lifecycle = "archived"  # nosemgrep: ep-word-literal -- lifecycle is Planning's fixed set, not a vocabulary
    return _Candidate(
        **identity,
        title=title,
        kind=PLAN_ANCHOR_KIND,
        lifecycle=lifecycle,
        signature=_signature(title, "", extra=(kind_field, *tags)),
        aliases=(),
        terms=terms_of(" ".join((title, kind_field, *tags))),
        categories=("action",),
    )


def _store_row_ref(manifest: Any, values: Mapping[str, Any]) -> str:
    """The canonical ref of a collection-store Planning row, or empty when the row names no valid key."""
    from .structured_collections import plan_ref

    try:
        return plan_ref(manifest.collection_id, str(values.get("plan_id") or ""))
    except ValueError:
        return ""


def _planning_item_pages(vault_root: Path, manifest: Any) -> dict[str, str]:
    """`plan_id` -> the item's own canonical page, for one Planning collection.

    Read through the same governed adapter and full-release gate the planning
    query uses, so a page is named only where its row was served. Empty when
    the collection cannot be read: the anchor then reports its home, as it
    did before.
    """
    from . import record_formats, record_governance

    try:
        snapshot = record_formats.load_adapter(
            Path(vault_root),
            manifest,
            authorize_path=record_governance.full_release_filter(Path(vault_root)),
        ).read()
    except Exception:  # noqa: BLE001 - an unreadable collection costs the item refs only
        log.debug("activation index: planning item pages unavailable", exc_info=True)
        return {}
    return {
        str(record.identity.key): str(record.source.path)
        for record in snapshot.records
        if record.identity.key and record.source.path
    }


#: Bounds a project anchor's own member-page neighbourhood — the number of
#: paths recorded as the project's `links`. Deliberately its OWN constant,
#: distinct from `MAX_LINKS_PER_ANCHOR` (the generic wikilink-edge cap): a
#: project's neighbourhood is a curated "what's current in this project" set
#: the units lane reads material from, not an incidental link count, and the
#: two are tuned on different accounts.
PROJECT_ANCHOR_MEMBER_CAP = 24


def _member_recency_key(updated: str) -> tuple[int, object]:
    """Sort key: a real moment orders by `temporal.sort_key`; absent/unparsable
    sorts last. The leading `0`/`1` keeps the two shapes from ever being
    compared against each other — Python only inspects a tuple's later
    positions once the earlier ones tie, and two members with no date at all
    tie here at `(0, None)` and fall through to the caller's own tie-break.
    """
    from . import temporal

    moment = temporal.parse(updated) if updated else None
    if moment is None:
        return (0, None)
    return (1, temporal.sort_key(moment))


def _bounded_project_members(members: Sequence[tuple[str, str, bool]]) -> tuple[str, ...]:
    """The capped, deterministic member-path list for one project anchor.

    Most recently updated first, capped at `PROJECT_ANCHOR_MEMBER_CAP`. Two
    stable sorts — path ascending, then recency descending — because Python's
    `sort` is stable: the second sort keeps the first sort's order wherever
    its own key does not decide, which is exactly the deterministic
    tie-break a same-recency (or entirely undated) member set needs.
    """
    ordered = sorted({rel: updated for rel, updated, _standing in members}.items())
    ordered.sort(key=lambda item: _member_recency_key(item[1]), reverse=True)
    return tuple(path for path, _updated in ordered[:PROJECT_ANCHOR_MEMBER_CAP])


def _standing_page(members: Sequence[tuple[str, str, bool]]) -> str:
    """The one page a project declares standing, or `""`.

    A page declares itself with frontmatter `standing: true` and belongs to
    the project by its own `project` or `projects`. Several declarations
    (a superseded method note left in place) resolve to the most recently
    updated, ties broken by path, so exactly one page stands per project.
    The declaration is the walk's own reading of the page; nothing is read
    twice.
    """
    latest = {rel: (updated, standing) for rel, updated, standing in members}
    declared = [(rel, updated) for rel, (updated, standing) in latest.items() if standing]
    if not declared:
        return ""
    declared.sort(key=lambda item: item[0])
    declared.sort(key=lambda item: _member_recency_key(item[1]), reverse=True)
    return declared[0][0]


def _project_candidates(
    vault_root: Path,
    member_paths: Mapping[str, Sequence[tuple[str, str, bool]]],
    *,
    registry: Any = None,
) -> tuple[list[_Candidate], dict[str, list[tuple[str, str, str]]]]:
    """Project-key anchors, and their member pages as the anchor's own links.

    `member_paths` is `project key -> (rel_path, updated, standing)`, gathered by
    `_walk_page_entries` from the single walk it already does — never a
    second enumeration. A project anchor has no page of its own (`path` stays
    `""`), so before this its `AnchorFacts.neighbourhood` was empty by
    construction: `close-memory-loop`'s design.md already named this
    "pathless project identities" that "still compete" for resolution and
    then carry no material (root cause 1). The bounded, most-recently-updated
    member subset becomes the anchor's `links`, which is exactly what
    `working_set._neighbourhood_paths` and `_units_lane` already read for
    every other anchor kind — no new lane, no new disclosure path: a member
    page still reaches a packet only through the units lane's existing
    catalogue read and the unconditional egress guard.

    Membership is read from `find_corpus.all_projects` (frontmatter `project`/
    `projects`), the SAME predicate `find_corpus.passes_filters` already
    scopes a project's pages with elsewhere. `page.scope` was the first
    candidate and was rejected: it is a per-PAGE-TYPE projection for the
    public search result shape, and for `entity`, `production-log`,
    `experiment` and `source` pages it returns the entity type/medium/domain/
    source type and never falls through to the page's own `project`/
    `projects` field at all — so it is not what ties an entity, a production
    log, an experiment or a source page to a project key, only what a search
    result shows as that page's "scope" column.
    """
    from . import project_keys

    try:
        if registry is None:
            registry = project_keys.load_project_registry(Path(vault_root))
    except Exception:  # noqa: BLE001 - a missing registry costs project anchors only
        log.debug("activation index: project registry unavailable", exc_info=True)
        return [], {}
    out: list[_Candidate] = []
    edges: dict[str, list[tuple[str, str, str]]] = {}
    for key in registry.keys:
        folder = registry.folder_for(key) or key
        category = registry.category_for(key)
        anchor_id = f"project:{key}"
        members = _bounded_project_members(member_paths.get(key, ()))
        out.append(
            _Candidate(
                anchor_id=anchor_id,
                path="",
                ref=anchor_id,
                title=str(folder).strip(),
                kind=PROJECT_ANCHOR_KIND,
                lifecycle="active",
                signature=_signature(str(folder), "", extra=(key, category)),
                aliases=(normalize(key),),
                terms=terms_of(" ".join((str(folder), key, category))),
                categories=(),
                # The KEPT member set (post-cap) is part of what identifies
                # this generation of the anchor: it must change the source
                # signature so `update()` republishes when it does, exactly
                # as any other anchor's incremental update already reacts to
                # its own source signature changing.
                source_signature=f"{key}:{folder}:{category}:{','.join(members)}",
            )
        )
        rows = [(path, "project_member", "outbound") for path in members]
        standing = _standing_page(member_paths.get(key, ()))
        if standing:
            rows.append((standing, STANDING_RELATION, "outbound"))
        if rows:
            edges[anchor_id] = rows
    return out, edges


def projects_now(vault_root: Path) -> dict[str, _Candidate]:
    """The anchor of each project that the registry has now, by anchor id, without the project's member pages."""
    return {candidate.anchor_id: candidate for candidate in _project_candidates(vault_root, {})[0]}


def _resolve_links(
    outbound: Mapping[str, tuple[str, ...]],
    names: Mapping[str, Sequence[str]],
    anchor_paths: Mapping[str, str],
    replaced: source_corrections.Silence = source_corrections.NOTHING_REPLACED,
) -> dict[str, list[tuple[str, str, str]]]:
    """Turn wikilink names into edges between the pages the index knows.

    A page that a correction replaced gets no edge: no reply may name it, and
    it would use up a place under the cap that a page that speaks could have.

    Both directions are recorded. An anchor's neighbourhood is what corroborates
    it and what bounds its lanes, and a hub that is linked TO but links nowhere
    would otherwise have no neighbourhood at all.
    """
    edges: dict[str, list[tuple[str, str, str]]] = {}
    overflow: dict[str, list[tuple[str, str, str]]] = {}

    def _add(anchor_id: str, target: str, direction: str) -> None:
        bucket = edges.setdefault(anchor_id, [])
        row = (target, "wikilink", direction)
        if row in bucket:
            return
        if len(bucket) < MAX_LINKS_PER_ANCHOR:
            bucket.append(row)
            return
        if direction == "inbound":
            spill = overflow.setdefault(anchor_id, [])
            extra = (target, OVERFLOW_RELATION, direction)
            if extra not in spill and len(spill) < MAX_OVERFLOW_LINKS_PER_ANCHOR:
                spill.append(extra)

    for source_rel, targets in outbound.items():
        if replaced.covers(source_rel):
            continue
        source_anchor = anchor_paths.get(source_rel)
        for name in targets:
            for target_rel in names.get(name) or ():
                if target_rel == source_rel or replaced.covers(target_rel):
                    continue
                if source_anchor is not None:
                    _add(source_anchor, target_rel, "outbound")
                target_anchor = anchor_paths.get(target_rel)
                if target_anchor is not None:
                    _add(target_anchor, source_rel, "inbound")
    for anchor_id, rows in overflow.items():
        edges[anchor_id].extend(rows)
    return edges


# --------------------------------------------------------------------------- #
# The sidecar
# --------------------------------------------------------------------------- #

_CACHE_LOCK = threading.Lock()
_ROW_CACHE: dict[Path, tuple[tuple[int, int, int], tuple[AnchorRow, ...]]] = {}
#: The signature-vector matrix, read once per write token: (fingerprint the
#: vectors were made with, anchor ids, read-only L2-normalised float32 matrix).
_MATRIX_CACHE: dict[Path, tuple[tuple[int, int, int], tuple[str | None, tuple[str, ...], Any]]] = {}
#: `index_meta.learned_alias_rejected`, read with the rows and on the same
#: token, so reporting it costs the request nothing.
_REJECTED_CACHE: dict[Path, tuple[tuple[int, int, int], int]] = {}
#: The catalogue rows each sidecar holds, as this process last wrote or read them (`_AppliedCatalogue`).
_APPLIED: dict[Path, _AppliedCatalogue] = {}
#: What each sidecar's last write read (`_BuildInputs`), valid while the sidecar's token is the one it holds.
#: Bounded like `_PAGE_MEMO`, whose listing each entry also keeps alive: an evicted sidecar gets a whole update.
_BUILT: OrderedDict[Path, _BuildInputs] = OrderedDict()


# --------------------------------------------------------------------------- #
# The collection-manifest registry
# --------------------------------------------------------------------------- #

#: Generations kept per vault: the current one, and one previous so a request
#: that read the generation just before an update completed is still served
#: from the registry rather than paying for a sweep of its own.
MANIFEST_REGISTRY_GENERATIONS = 2
#: Vaults kept, least-recently-published evicted first. One server serves one
#: vault; the bound exists so a process that touches many (the test suite, a
#: multi-vault tool) cannot grow this without limit.
MANIFEST_REGISTRY_VAULTS = 8

_MANIFEST_REGISTRY_LOCK = threading.Lock()

#: The identity of a vault's sidecar: its `(epoch, instance)`, generation
#: excluded. `instance` is stamped once, at random, when a sidecar's meta table
#: is created, so it differs for every sidecar ever built -- which is exactly
#: what tells a rebuilt counter apart from an older one.
_SidecarIdentity = tuple[int, int]

#: The identity a caller with no token gets. Every such caller shares it, so
#: they behave among themselves exactly as the generation-only key did, and a
#: real sidecar's entries are never served to them or theirs to it.
_ANONYMOUS_IDENTITY: _SidecarIdentity = (0, 0)

#: vault -> (that vault's sidecar identity, generation -> manifests).
#:
#: Keyed on the sidecar, not on a number, because a generation is only
#: meaningful within the sidecar that issued it. Keyed on the number alone this
#: had two measured failures, both of them the sweep coming back to the request
#: thread: a sidecar deleted and rebuilt restarts its counter at 1, so its own
#: rebuild was evicted by the dead sidecar's higher numbers and every request
#: after it missed and declined to store; and until the counter climbed back,
#: the dead sidecar's manifests were served as if they described this vault.
#: `_ROW_CACHE` next door has always keyed on the whole token for the same
#: reason.
_MANIFEST_REGISTRY: OrderedDict[
    str, tuple[_SidecarIdentity, dict[int, tuple[Any, ...]]]
] = OrderedDict()
#: What the discovery inside ONE `_write` call saw, before the write that will
#: give it a generation. A single-element box installed by `_write` before it
#: collects and read by it after, so the set an update discovered belongs to
#: that update and to nothing else.
#:
#: Keyed per vault, this was shared: a concurrent update whose discovery FAILED
#: cleared the set another update was holding, and that generation was then
#: never published at all — every request at it went back to the sweep. A
#: `ContextVar` is per-thread and per-task, and discovery and publication
#: happen in the same call on the same thread, so no update can reach another's
#: box. Each `_write` installs a fresh one, which is why nothing resets it: a
#: box left behind is replaced before it can be read again.
_PENDING_MANIFESTS: ContextVar[list[tuple[Any, ...] | None] | None] = ContextVar(
    "exomem_working_set_pending_manifests", default=None
)


def _vault_key(vault_root: Path) -> str:
    """One vault, one key, however the caller spelled it.

    Keyed on the unresolved path, a symlinked or dotted spelling of one vault
    silently got its own entry: every request through that spelling missed,
    swept, and published into a second copy nothing else read. On the read side
    this runs inside the request's resolution scope, so it costs one resolution
    per request; on the publish side it is the index update, which can afford
    one.
    """
    from . import state_paths

    return str(state_paths.resolved_vault_path(vault_root, expanduser=False))


def sidecar_identity(token: Sequence[int] | None) -> _SidecarIdentity:
    """`(epoch, instance)` from a sidecar token, or the anonymous identity."""
    if token is None:
        return _ANONYMOUS_IDENTITY
    try:
        epoch, _generation, instance = (int(part) for part in token)
    except (TypeError, ValueError):
        return _ANONYMOUS_IDENTITY
    return (epoch, instance)


def publish_collection_manifests(
    vault_root: Path,
    generation: int,
    manifests: Sequence[Any],
    *,
    token: Sequence[int] | None = None,
) -> None:
    """Publish one index generation's collection manifests for request threads.

    The value is frozen into a tuple BEFORE the lock is taken, so a reader can
    only ever see a whole generation or no generation at all — there is no
    moment at which a half-built entry is reachable. Nothing under the lock
    touches the filesystem.

    A publish under a sidecar identity this vault has not got entries for
    REPLACES them all. They describe a sidecar that no longer exists, and the
    publisher is the index update, which by construction is holding the live
    one — so the generations either side of a rebuild are not comparable and
    the old ones are not evidence about anything.
    """
    entry = tuple(manifests)
    key = _vault_key(vault_root)
    identity = sidecar_identity(token)
    with _MANIFEST_REGISTRY_LOCK:
        held = _MANIFEST_REGISTRY.get(key)
        if held is None or held[0] != identity:
            generations: dict[int, tuple[Any, ...]] = {}
            _MANIFEST_REGISTRY[key] = (identity, generations)
        else:
            generations = held[1]
        generations[int(generation)] = entry
        # By HIGHEST generation, never by publish recency, and only ever among
        # generations of ONE sidecar. Evicting the least recently published let
        # a straggler that had captured an older generation republish under its
        # stale number and push the live generations out, putting the sweep it
        # had just paid for back on the next request thread. Comparing numbers
        # across sidecars did the same thing for a different reason, which is
        # why a new identity replaces the entries rather than competing with
        # them.
        for stale in sorted(generations)[:-MANIFEST_REGISTRY_GENERATIONS]:
            generations.pop(stale, None)
        _MANIFEST_REGISTRY.move_to_end(key)
        while len(_MANIFEST_REGISTRY) > MANIFEST_REGISTRY_VAULTS:
            _MANIFEST_REGISTRY.popitem(last=False)


def published_collection_manifests(
    vault_root: Path, generation: int, *, token: Sequence[int] | None = None
) -> tuple[Any, ...] | None:
    """This generation's published manifests, or `None` when there are none.

    A generation only means anything within the sidecar that issued it, so an
    entry published under a different sidecar identity is not an answer to this
    question and is reported as absent.

    `None` and `()` are different answers and must stay so: a vault with no
    collections publishes an empty tuple, and reading that as "nothing was
    published" would charge every request a sweep that can only ever find
    nothing.
    """
    key = _vault_key(vault_root)
    identity = sidecar_identity(token)
    with _MANIFEST_REGISTRY_LOCK:
        held = _MANIFEST_REGISTRY.get(key)
        if held is None or held[0] != identity:
            return None
        return held[1].get(int(generation))


class ManifestReadBudgetExhausted(RuntimeError):
    """The request's budget ended a manifest discovery, so there is no manifest set to serve or to publish.

    An `Exception`, unlike `request_budget.ReadBudgetExhausted`, so each caller that already treats a failed
    discovery as "no evidence for this answer" keeps doing so.
    """


@contextmanager
def within_request_budget() -> Iterator[None]:
    """Run a manifest discovery under the request's deadline, a stage reserve before it, unless one is bound already."""
    budget = request_budget.current()
    if budget is None or request_budget.current_checkpoint() is not None:
        yield  # no deadline, or a caller that owns its own allowance and its own refusal
        return
    try:
        with request_budget.leaving(request_budget.ACTIVATION_STAGE_RESERVE_SECONDS):
            with request_budget.checking_budget(request_budget.current()):
                yield
    except request_budget.ReadBudgetExhausted:
        budget.note_truncated("working_set.collection_manifests")
        raise ManifestReadBudgetExhausted("working_set.collection_manifests") from None


def collection_manifests(
    vault_root: Path, generation: int, *, token: Sequence[int] | None = None
) -> tuple[Any, ...]:
    """The manifests activation reads, without enumerating a single directory.

    Served from what the index update published for this generation. A miss —
    the first request in a process, a one-process-per-call CLI, an index another
    process has since moved on — computes once through the ordinary discovery
    and publishes the result, so the miss is paid once rather than per request.
    A discovery that fails raises, exactly as calling it directly would: the
    callers here already treat unavailable manifests as no evidence. One that the
    request's budget ends raises `ManifestReadBudgetExhausted` and falls back to no
    other discovery, which would walk the vault past the deadline.
    """
    if bound_writer(vault_root) is not None:
        from . import structured_collections

        with within_request_budget():
            return structured_collections.discover_collections(Path(vault_root))
    published = published_collection_manifests(vault_root, generation, token=token)
    if published is not None:
        return published
    from . import recall_request, structured_collections
    from .cli_ops import OpError
    from .collection_store import runtime as store_runtime
    from .collection_store.connection import CollectionStoreError
    from .governance import principal

    def discover() -> tuple[Any, ...]:
        return tuple(structured_collections.discover_collections(Path(vault_root)))

    try:
        # The shared set is the owner's, as `_write` derives it, and no request binds this
        # thread to the store, so the store this process serves is read beside its thread.
        with principal.owner_local_producer(vault_root, "working_set_index"), within_request_budget():
            manifests = store_runtime.read_served(vault_root, discover)
    except (CollectionStoreError, OpError):
        # A store that cannot answer now leaves its collections out of this answer alone:
        # publishing that set would keep them out until the index next moves.
        log.debug("activation: the collection store could not answer manifest discovery", exc_info=True)
        # This answer is never published, so each ask in one recall walked the vault again. The request
        # keeps it and the next request asks anew; a published miss still pays (and is cut) on its own.
        with within_request_budget():
            return recall_request.memo(
                ("working-set-unpublished-manifests", _vault_key(vault_root), int(generation),
                 sidecar_identity(token)),
                discover,
            )
    if _may_store(vault_root, generation, sidecar_identity(token)):
        publish_collection_manifests(vault_root, generation, manifests, token=token)
    return manifests


def _may_store(
    vault_root: Path, generation: int, identity: _SidecarIdentity
) -> bool:
    """Whether a READER may keep what it just computed.

    Two refusals, both of them "this request cannot prove its answer is the
    current one":

    * a straggler that captured an older generation of the SAME sidecar serves
      itself and leaves the registry alone — storing would be a write on behalf
      of a generation nobody is serving any more, and the entry it would occupy
      belongs to the generations that are;
    * a reader whose token names a different sidecar from the one this vault
      holds entries for stores nothing and evicts nothing. Only the index
      update, which holds the live sidecar by construction, may replace a
      vault's entries wholesale; a reader cannot tell whether its own token
      died under it or the registry's did.

    The price of that second refusal, stated so nobody has to rediscover it: if
    ANOTHER process recreates the sidecar, this process holds entries under the
    dead identity and every request here misses and declines to store, so each
    one computes for itself until this process's own index update publishes
    under the new identity. A managed runtime reaches that through the ordinary
    background build whenever the index looks stale; a runtime that never
    updates would keep computing. Letting a reader replace on an identity
    mismatch would close it — its token is the one it just read from the live
    sidecar — at the cost of one extra computation whenever a sidecar is
    recreated mid-request. That is a deliberate open choice, not an oversight.
    """
    key = _vault_key(vault_root)
    with _MANIFEST_REGISTRY_LOCK:
        held = _MANIFEST_REGISTRY.get(key)
        if held is None:
            return True
        if held[0] != identity:
            return False
        return not held[1] or int(generation) >= max(held[1])


def records_manifests(
    vault_root: Path, generation: int, *, token: Sequence[int] | None = None
) -> tuple[Any, ...]:
    """Just the Records-profile manifests, which is all activation asks for."""
    return tuple(
        manifest
        for manifest in collection_manifests(vault_root, generation, token=token)
        if str(getattr(manifest, "semantic_profile", "")) == "records"
    )


@dataclass
class _Discovery:
    """What one update found out about the collections of the store, for its write to record beside the stamp."""

    #: Whether it could not read collections that a store owns (`store_unread`).
    store_unread: bool = False
    #: `record_governance.stored_plan_heads` from before the update read any collection, or None when it is unknown.
    plan_heads: Mapping[str, str] | None = None
    #: The Planning collections of the store that it could not read whole, by manifest path.
    plans_failed: tuple[str, ...] = ()
    #: The store's commit point from before the update read any page, or None outside a store.
    page_point: int | None = None


#: THIS update's discovery. A box like `_PENDING_MANIFESTS` and for the same reason.
_DISCOVERY: ContextVar[_Discovery | None] = ContextVar("exomem_working_set_discovery", default=None)


def _note_store_unread(unread: bool) -> None:
    """Hold whether this update's discovery missed store collections until its write records it."""
    found = _DISCOVERY.get()
    if found is not None:
        found.store_unread = unread


def _note_plans_failed(paths: Sequence[str]) -> None:
    """Hold the Planning collections that this update could not read whole until its write records it."""
    found = _DISCOVERY.get()
    if found is not None:
        found.plans_failed = tuple(paths)


def _note_discovered_manifests(manifests: Sequence[Any] | None) -> None:
    """Hold what THIS update just discovered until its write names a generation.

    A failed discovery empties its own update's box and no other's. Outside a
    `_write` there is no box and this does nothing, which is what keeps a
    stubbed `_collection_candidates` from publishing anything.
    """
    box = _PENDING_MANIFESTS.get()
    if box is None:
        return
    box[0] = None if manifests is None else tuple(manifests)


def _publish_pending_manifests(
    vault_root: Path, generation: int, *, token: Sequence[int] | None = None
) -> None:
    """Publish the discovery this write was built from, under its generation.

    Called on EVERY completed write, including the one that found nothing
    changed. That is what makes the registry's freshness independent of whether
    the generation moved: a manifest edit that somehow left the generation
    where it was is still republished by the update that saw it.
    """
    box = _PENDING_MANIFESTS.get()
    pending = None if box is None else box[0]
    if pending is None:
        return
    publish_collection_manifests(vault_root, generation, pending, token=token)


def reset_collection_manifests_for_tests() -> None:
    """Drop every published manifest set.

    The pending box is not touched: it belongs to one in-flight `_write` on one
    thread, and there is none in flight when a test calls this.
    """
    with _MANIFEST_REGISTRY_LOCK:
        _MANIFEST_REGISTRY.clear()


#: Each table that holds the rows of one anchor, keyed by its `anchor_id` first, and its other columns.
#: A write replaces every row of an anchor whose rows changed, so a delete needs only the anchor id.
_ANCHOR_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("anchors", ("path", "ref", "title", "kind", "lifecycle", "signature", "source_signature")),
    ("anchor_aliases", ("alias",)),
    ("anchor_categories", ("category",)),
    ("anchor_entity_types", ("entity_type",)),
    ("anchor_relationships", ("relationship",)),
    ("anchor_rows", ("row_ref",)),
    ("anchor_links", ("other_path", "relation_type", "direction")),
    ("anchor_term_rows", ("term",)),
)
#: Every catalogue table `_write` diffs. The term index (`anchor_terms`) and the vectors are diffed apart.
_CATALOGUE_TABLES: tuple[str, ...] = (*(table for table, _columns in _ANCHOR_TABLES), "page_names", "term_anchor_counts")

#: One anchor's rows in each `_ANCHOR_TABLES` table, without its id: the value of a one-column table,
#: the tuple of a wider one.
_AnchorRows = tuple[frozenset[Any], ...]


def log_entry_at(root: Path, freshness_stamp: str | None) -> str:
    """The entry of the store's change log that a build records beside its freshness key (`read.log_entry_at`)."""
    from .vault_store import read as store_read

    return store_read.log_entry_at(root, freshness_stamp)


def _record_state(conn: sqlite3.Connection, freshness_stamp: str | None, log_entry: str) -> None:
    """Record, inside the caller's transaction, the vault's state that this build read: its freshness key, and the
    entry of the store's change log there, which says which store the key counts in (`log_entry_at`)."""
    if freshness_stamp is not None:
        conn.executemany(
            "INSERT OR REPLACE INTO index_meta (key, value) VALUES (?, ?)",
            (("freshness_key", freshness_stamp), ("freshness_entry", log_entry)),
        )


def _record_discovery(conn: sqlite3.Connection, found: _Discovery) -> None:
    """Record, inside the caller's transaction, whether this build missed store collections (`store_unread`), and the
    state of each Planning collection that it read (`plans_behind`). A build that missed some carried the rows of
    before, so the states of before stand too. So does the state of one that it could not read whole, with the
    time since when the index is behind it. The point its pages were read at (`pages_behind`) goes beside them."""
    if found.page_point is None:
        conn.execute("DELETE FROM index_meta WHERE key = 'page_point'")
    else:
        conn.execute("INSERT OR REPLACE INTO index_meta (key, value) VALUES ('page_point', ?)", (str(found.page_point),))
    if found.store_unread:
        conn.execute("INSERT OR REPLACE INTO index_meta (key, value) VALUES ('store_unread', '1')")
        return
    conn.execute("DELETE FROM index_meta WHERE key = 'store_unread'")
    if found.plan_heads is not None:
        heads = dict(found.plan_heads)
        if found.plans_failed:
            row = conn.execute("SELECT value FROM index_meta WHERE key = 'plan_heads'").fetchone()
            before = json.loads(row[0]) if row else {}
            heads = {path: head for path, head in heads.items() if path not in found.plans_failed}
            heads |= {path: before[path] for path in found.plans_failed if path in before}
        conn.execute(
            "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('plan_heads', ?)",
            (json.dumps(heads, sort_keys=True),),
        )
        row = conn.execute("SELECT value FROM index_meta WHERE key = 'plans_behind_since'").fetchone()
        since, now = json.loads(row[0]) if row else {}, datetime.now(UTC).isoformat(timespec="seconds")
        behind = {path: since.get(path, now) for path in sorted(found.plans_failed)
                  if heads.get(path) != found.plan_heads.get(path)}
        conn.execute("INSERT OR REPLACE INTO index_meta (key, value) VALUES ('plans_behind_since', ?)",
                     (json.dumps(behind),))


def plans_behind_since(vault_root: Path) -> dict[str, str]:
    """The Planning collections that the builds since this time could not read whole, by manifest path. For the
    owner's doctor alone: no reply may name one, for its caller may not be allowed to know of it."""
    if not (path := sidecar_path(vault_root)).is_file():
        return {}
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT value FROM index_meta WHERE key = 'plans_behind_since'").fetchone()
    return json.loads(row[0]) if row else {}


def _store_point(vault_root: Path) -> int | None:
    """The store's commit point now (`pages_behind`), or None outside a store."""
    from .vault_store import read as store_read

    if not find_corpus.store_serves(vault_root):
        return None
    with store_read.snapshot(vault_root) as view:
        return view.audit_point()


def _begin_discovery(vault_root: Path, *, page_point: int | None = None) -> _Discovery:
    """Install this update's own box for what its discovery finds, and return it.

    `page_point` is the point that an earlier read of the pages began at.

    Read at every publish point of the update. A fresh one per update is what keeps two concurrent updates
    of one vault out of each other's way, so it is never reset: the next update replaces it.
    """
    from . import record_governance

    _PENDING_MANIFESTS.set([None])
    found = _Discovery(page_point=_store_point(vault_root) if page_point is None else page_point)
    try:
        # Before any item is read, so a commit during the build leaves the index behind and never ahead.
        found.plan_heads = record_governance.stored_plan_heads(vault_root)
    except Exception:  # noqa: BLE001 - the recorded states then stand, and a request asks for another build
        log.debug("activation index: the Planning collections' states are unavailable", exc_info=True)
    _DISCOVERY.set(found)
    return found


def _anchor_rows(
    candidates: Sequence[_Candidate], edges: Mapping[str, Sequence[tuple[str, str, str]]]
) -> dict[str, _AnchorRows]:
    """Every row one build leaves in each `_ANCHOR_TABLES` table, by anchor."""
    return {
        c.anchor_id: (
            frozenset(((c.path, c.ref, c.title, c.kind, c.lifecycle, c.signature, c.source_signature),)),
            frozenset(c.aliases),
            frozenset(c.categories),
            frozenset((c.entity_type,) if c.entity_type else ()),
            frozenset((c.relationship,) if c.relationship else ()),
            frozenset((c.row_ref,) if c.row_ref else ()),
            frozenset(edges.get(c.anchor_id, ())),
            frozenset(c.terms),
        )
        for c in candidates
    }


@dataclass(frozen=True, slots=True)
class _AppliedCatalogue:
    """What the catalogue rows of one sidecar are, and the token they hold at.

    `_write` reads the rows whole once, then keeps a digest of what it writes (`_APPLIED`), and diffs
    the next build against that while the sidecar's token still matches. Another writer, a wipe and
    a schema change each move the token, so the write after them reads the rows whole again.
    """

    token: tuple[int, int, int]
    #: Anchor id -> `hash()` of its rows, for every anchor id that any anchor table holds. A digest,
    #: not the rows: the rows of every anchor cost more memory than the whole read they replace
    #: saves, and a write deletes an anchor's rows by its id alone.
    anchors: Mapping[str, int]
    anchor_count: int
    #: Name -> `hash()` of the paths that bear it (`page_names`).
    page_names: Mapping[str, int]
    term_counts: Mapping[str, int]
    #: Anchor id -> `hash()` of the terms of its term-index row, and that row's rowid; None without FTS5.
    fts_terms: Mapping[str, int] | None
    fts_rowids: Mapping[str, int]
    #: The rowids of term-index rows beyond each anchor's first, which a write removes.
    fts_extra: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class _BuildInputs:
    """What the last write of one sidecar read, so an update can tell that none of it has moved.

    The store's change log names the pages a commit changed, and `_carry_unchanged` takes the log's word for
    the knowledge base when it names none and everything else the build reads is checked here: the
    conventions and managed root the entries derive under, the semantic registry the aliases are decided by,
    the collection and Planning anchors (a collection commit leaves no log row), the stored vectors, and the
    sidecar itself (`token`). Held only for a store-mode build whose walk kept no unowned file.
    """

    token: tuple[int, int, int]
    context: Any
    semantic_registry: Any
    collections: tuple[list[_Candidate], list[_Candidate]]
    #: The store listing the walk ended on, which the change log is read from.
    listing: _StoreListing
    #: `(encoder fingerprint, whether every anchor with a signature has a vector)`; None when embeddings were off.
    vectors: tuple[str | None, bool] | None


@dataclass(frozen=True, slots=True)
class _CatalogueDiff:
    """The writes that turn one `_AppliedCatalogue` into a build's rows."""

    #: Anchors whose rows go: the removed ones and the ones whose rows changed.
    dropped: tuple[str, ...]
    #: The added anchors and the changed ones, with their new rows.
    written: Mapping[str, _AnchorRows]
    #: Names whose rows go, and the `(name, path)` rows of the names that changed or came.
    names_dropped: tuple[str, ...]
    names_added: tuple[tuple[str, str], ...]
    counts_removed: tuple[str, ...]
    counts_written: tuple[tuple[str, int], ...]
    #: The anchors whose term-index row goes, every term-index row to delete by rowid (theirs and
    #: `fts_extra`), and the `(terms, anchor_id)` rows to insert.
    fts_stale: tuple[str, ...]
    fts_removed: tuple[int, ...]
    fts_added: tuple[tuple[str, str], ...]

    @property
    def empty(self) -> bool:
        return not (
            self.dropped or self.written or self.names_dropped or self.names_added
            or self.counts_removed or self.counts_written or self.fts_removed or self.fts_added
        )


@dataclass(frozen=True, slots=True)
class _BuiltCatalogue:
    """The catalogue rows one build leaves, with the digests `_AppliedCatalogue` keeps of them."""

    anchors: Mapping[str, _AnchorRows]
    anchor_digests: Mapping[str, int]
    page_names: Mapping[str, frozenset[str]]
    name_digests: Mapping[str, int]
    term_counts: Mapping[str, int]
    terms_text: Mapping[str, str]
    terms_digests: Mapping[str, int]

    @classmethod
    def of(
        cls,
        candidates: Sequence[_Candidate],
        edges: Mapping[str, Sequence[tuple[str, str, str]]],
        page_names: Mapping[str, Sequence[str]],
        term_counts: Mapping[str, int],
    ) -> _BuiltCatalogue:
        anchors = _anchor_rows(candidates, edges)
        names = {name: frozenset(paths) for name, paths in page_names.items()}
        terms_text = {candidate.anchor_id: " ".join(candidate.terms) for candidate in candidates}
        return cls(
            anchors=anchors,
            anchor_digests=_digests(anchors),
            page_names=names,
            name_digests=_digests(names),
            term_counts=dict(term_counts),
            terms_text=terms_text,
            terms_digests=_digests(terms_text),
        )

    def applied(
        self, token: tuple[int, int, int], anchor_count: int, fts_rowids: Mapping[str, int] | None
    ) -> _AppliedCatalogue:
        """What the sidecar holds once this build is written under `token`."""
        return _AppliedCatalogue(
            token=token,
            anchors=self.anchor_digests,
            anchor_count=anchor_count,
            page_names=self.name_digests,
            term_counts=self.term_counts,
            fts_terms=None if fts_rowids is None else self.terms_digests,
            fts_rowids={} if fts_rowids is None else fts_rowids,
        )


def _digests(values: Mapping[str, Any]) -> dict[str, int]:
    return {key: hash(value) for key, value in values.items()}


def _catalogue_diff(base: _AppliedCatalogue, build: _BuiltCatalogue) -> _CatalogueDiff:
    """The writes that leave exactly a build's rows where `base` stands.

    Item-view differences keep the comparison in C. Two different row sets with one 64-bit hash
    would keep the older rows until the next rebuild, a chance that is negligible next to a crash.
    """
    anchors, anchor_digests = build.anchors, build.anchor_digests
    page_names, name_digests = build.page_names, build.name_digests
    term_counts, terms_text, terms_digests = build.term_counts, build.terms_text, build.terms_digests
    moved = anchor_digests.items() - base.anchors.items()
    written = {anchor_id: anchors[anchor_id] for anchor_id, _digest in moved}
    dropped = tuple((base.anchors.keys() - anchors.keys()) | (written.keys() & base.anchors.keys()))
    names_moved = [name for name, _digest in name_digests.items() - base.page_names.items()]
    names_dropped = tuple((base.page_names.keys() - page_names.keys()) | (set(names_moved) & base.page_names.keys()))
    names_added = tuple((name, path) for name in names_moved for path in page_names[name])
    counts_removed = tuple(base.term_counts.keys() - term_counts.keys())
    counts_written = tuple(term_counts.items() - base.term_counts.items())
    if base.fts_terms is None:
        fts_stale: tuple[str, ...] = ()
        fts_removed: tuple[int, ...] = ()
        fts_added: tuple[tuple[str, str], ...] = ()
    else:
        fts_stale = tuple(anchor_id for anchor_id, _digest in base.fts_terms.items() - terms_digests.items())
        fts_removed = (*base.fts_extra, *(base.fts_rowids[anchor_id] for anchor_id in fts_stale))
        fts_added = tuple(
            (terms_text[anchor_id], anchor_id) for anchor_id, _digest in terms_digests.items() - base.fts_terms.items()
        )
    return _CatalogueDiff(
        dropped=dropped,
        written=written,
        names_dropped=names_dropped,
        names_added=names_added,
        counts_removed=counts_removed,
        counts_written=counts_written,
        fts_stale=fts_stale,
        fts_removed=fts_removed,
        fts_added=fts_added,
    )


class WorkingSetIndex:
    """One vault's activation sidecar. Read-mostly; every write bumps generation."""

    def __init__(self, vault_root: Path) -> None:
        self.vault_root = Path(vault_root)
        self._path: Path | None = None
        self._conn: sqlite3.Connection | None = None
        #: What `follow_the_vault` found of the anchors whose page moved, by id: the row now, or None.
        self._moved: dict[str, AnchorRow | None] = {}

    # -- lifecycle ---------------------------------------------------------- #

    @property
    def path(self) -> Path:
        if self._path is None:
            self._path = sidecar_path(self.vault_root)
        return self._path

    def available(self) -> bool:
        """False under the kill switch. Nothing is created or opened."""
        return not disabled()

    def readable(self) -> bool:
        """Whether the sidecar can be opened, even when it has no anchors yet."""
        return self._connect() is not None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def reset(self) -> None:
        """Drop the sidecar and every cached row — the disposability guarantee."""
        self.close()
        with _CACHE_LOCK:
            _ROW_CACHE.pop(self.path, None)
            _APPLIED.pop(self.path, None)
            _BUILT.pop(self.path, None)
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("activation index could not be removed: %s", self.path, exc_info=True)

    def _connect(self) -> sqlite3.Connection | None:
        if disabled():
            return None
        if self._conn is not None:
            return self._conn
        try:
            sidecar_store.ensure_sidecar_parent(self.path)
            conn = sqlite3.connect(self.path, timeout=5.0)
        except (OSError, sqlite3.Error):
            log.warning("activation index unavailable at %s", self.path, exc_info=True)
            return None
        sidecar_store.apply_sidecar_pragmas(conn)
        try:
            self._ensure_schema(conn)
        except sqlite3.Error:
            log.warning("activation index schema could not be prepared", exc_info=True)
            conn.close()
            return None
        self._conn = conn
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS anchors (
                anchor_id TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                ref TEXT,
                title TEXT NOT NULL,
                kind TEXT NOT NULL,
                lifecycle TEXT NOT NULL,
                signature TEXT NOT NULL,
                source_signature TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS anchor_aliases "
            "(anchor_id TEXT NOT NULL, alias TEXT NOT NULL, PRIMARY KEY (anchor_id, alias))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS anchor_categories "
            "(anchor_id TEXT NOT NULL, category TEXT NOT NULL, PRIMARY KEY (anchor_id, category))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS anchor_entity_types "
            "(anchor_id TEXT PRIMARY KEY, entity_type TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS anchor_relationships "
            "(anchor_id TEXT PRIMARY KEY, relationship TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS anchor_rows "
            "(anchor_id TEXT PRIMARY KEY, row_ref TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS anchor_links ("
            "anchor_id TEXT NOT NULL, other_path TEXT NOT NULL, "
            "relation_type TEXT NOT NULL, direction TEXT NOT NULL, "
            "PRIMARY KEY (anchor_id, other_path, relation_type, direction))"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS anchor_vectors "
            "(anchor_id TEXT PRIMARY KEY, signature_digest TEXT NOT NULL DEFAULT '', vector BLOB NOT NULL)"
        )
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS anchor_terms "
                "USING fts5(terms, anchor_id UNINDEXED, tokenize='unicode61')"
            )
        except sqlite3.Error:
            # FTS5 absent: `lexical_overlap` falls back to the stored term rows.
            log.info("activation index: FTS5 unavailable; lexical overlap uses stored terms")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS anchor_term_rows "
            "(anchor_id TEXT NOT NULL, term TEXT NOT NULL, PRIMARY KEY (anchor_id, term))"
        )
        # v5: how many anchors' OWN title/alias names a normalised, folded term
        # — never the broader `terms` (which also folds in sections and tags).
        # This is the structural count `rare_term` measures rarity against; it
        # is never a relevance score and never leaves the server.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS term_anchor_counts "
            "(term TEXT PRIMARY KEY, anchor_count INTEGER NOT NULL)"
        )
        # `meta` is integer-valued by the shared sidecar contract, and the
        # freshness key the index was built at is text. A second, text-valued
        # table keeps the shared token table exactly as every other sidecar
        # writes it rather than widening its type for one consumer.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS index_meta "
            "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS anchor_term_rows_term ON anchor_term_rows(term)")
        # Every KB page's wikilink-resolvable names -> its vault-relative path.
        # `_walk_page_entries` already computes this map to resolve anchor links; it
        # is persisted rather than discarded so the egress guard can resolve a
        # stem found in authored prose WITHOUT a corpus walk and without needing a
        # warm semantic snapshot. It covers the vault's page set, not only anchors.
        # Keyed on the PAIR, not the name: `normalize()` folds case and Unicode
        # form, so `Widget.md` and `widget.md` share a key. A name resolves to
        # EVERY path that bears it, and the guard decides all of them — otherwise
        # the page that lost the row is never decided and a wikilink to the shared
        # stem is served against it.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS page_names "
            "(name TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY (name, path))"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS page_names_name ON page_names(name)")
        sidecar_store.ensure_meta_table(conn, "anchors", self.path.name)
        stored = conn.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()
        if stored is None:
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
                (SCHEMA_VERSION,),
            )
            conn.commit()
        elif int(stored[0]) != SCHEMA_VERSION:
            # A table whose columns changed is recreated, not just emptied. The
            # digest defaults to '' so the previous release's two-column insert
            # still succeeds after a rollback; an empty digest never matches.
            conn.execute("DROP TABLE IF EXISTS anchor_vectors")
            conn.execute(
                "CREATE TABLE anchor_vectors "
                "(anchor_id TEXT PRIMARY KEY, signature_digest TEXT NOT NULL DEFAULT '', vector BLOB NOT NULL)"
            )
            self._wipe(conn)

        # A conventions edit is handled EXACTLY like a schema-version mismatch
        # (`make-activation-conventions-vault-owned`, design.md decision 5):
        # the digest is over the EFFECTIVE conventions, so a rule change alone
        # — no vault file touched — still wipes and rebuilds every derived
        # alias and term count measured against the old list.
        from . import activation_conventions

        conventions_hash = activation_conventions.load_conventions(self.vault_root).conventions_hash
        stored_conventions = conn.execute(
            "SELECT value FROM meta WHERE key = 'conventions_hash'"
        ).fetchone()
        if stored_conventions is None:
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('conventions_hash', ?)",
                (conventions_hash,),
            )
            conn.commit()
        elif str(stored_conventions[0]) != conventions_hash:
            self._wipe(conn)
            conn.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('conventions_hash', ?)",
                (conventions_hash,),
            )
            conn.commit()

        from . import semantic_language_registry

        # The rows read the registry's categories alone (`_categories`), so a kind or label save,
        # which changes the hash but not what `beside_headings_digest` covers, keeps them.
        semantic = semantic_language_registry.load_registry(self.vault_root)
        semantic_digest = semantic_language_registry.beside_headings_digest(semantic)
        stored_semantic = conn.execute(
            "SELECT value FROM meta WHERE key = 'semantic_language_hash'"
        ).fetchone()
        stored_digest = conn.execute(
            "SELECT value FROM meta WHERE key = 'semantic_language_beside_headings'"
        ).fetchone()
        hash_changed = stored_semantic is None or str(stored_semantic[0]) != semantic.content_hash
        if hash_changed and (stored_digest is None or str(stored_digest[0]) != semantic_digest):
            self._wipe(conn)
        if hash_changed or stored_digest is None or str(stored_digest[0]) != semantic_digest:
            conn.executemany(
                "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                (("semantic_language_hash", semantic.content_hash),
                 ("semantic_language_beside_headings", semantic_digest)),
            )
            conn.commit()

    def _wipe(self, conn: sqlite3.Connection) -> None:
        """Scoped wipe: the derived rows go, the generation token keeps counting.

        Resetting the token instead would let a consumer that cached rows from
        the old schema believe its cache is current.
        """
        for table in (*_CATALOGUE_TABLES, "anchor_vectors", "index_meta"):
            conn.execute(f"DELETE FROM {table}")
        try:
            conn.execute("DELETE FROM anchor_terms")
        except sqlite3.Error:
            pass
        sidecar_store.bump_meta(conn, "generation")
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
            (SCHEMA_VERSION,),
        )
        conn.commit()
        with _CACHE_LOCK:
            _ROW_CACHE.pop(self.path, None)
            _MATRIX_CACHE.pop(self.path, None)
            _APPLIED.pop(self.path, None)
            _BUILT.pop(self.path, None)

    # -- reads -------------------------------------------------------------- #

    def generation(self) -> int:
        conn = self._connect()
        if conn is None:
            return 0
        return sidecar_store.read_meta_token(conn)[1]

    def token(self) -> tuple[int, int, int]:
        conn = self._connect()
        if conn is None:
            return (0, 0, 0)
        return sidecar_store.read_meta_token(conn)

    def freshness_stamp(self) -> str:
        """The recall freshness key this catalogue was last built at, or `""`.

        The staleness signal. An index whose stamp is behind the request's key was
        built from an older vault state, and the operation must refresh it or say
        so — never serve a packet whose generation block implies otherwise.
        """
        conn = self._connect()
        if conn is None:
            return ""
        try:
            row = conn.execute(
                "SELECT value FROM index_meta WHERE key = 'freshness_key'"
            ).fetchone()
        except sqlite3.Error:
            return ""
        return str(row[0]) if row else ""

    def built_at(self) -> tuple[str, str]:
        """The `freshness_stamp`, and the newest entry that the store's change log had at it (`read.log_entry_at`)."""
        conn = self._connect()
        try:
            found = {} if conn is None else dict(conn.execute(
                "SELECT key, value FROM index_meta WHERE key IN ('freshness_key', 'freshness_entry')").fetchall())
        except sqlite3.Error:
            found = {}
        return str(found.get("freshness_key", "")), str(found.get("freshness_entry", ""))

    def store_unread(self) -> bool:
        """Whether the last build could not read collections that a collection store owns.

        Such a build kept what it last built for them, or had nothing to keep. Either way it is behind the store
        once the store can be read again, whatever the freshness stamp says.
        """
        conn = self._connect()
        if conn is None:
            return False
        try:
            row = conn.execute("SELECT value FROM index_meta WHERE key = 'store_unread'").fetchone()
        except sqlite3.Error:
            return False
        return bool(row and row[0])

    def plan_heads(self) -> dict[str, str] | None:
        """The history entry at which the last build read each Planning collection of the store, by manifest path; None
        while no build has read any."""
        conn = self._connect()
        row = None if conn is None else conn.execute(
            "SELECT value FROM index_meta WHERE key = 'plan_heads'").fetchone()
        return json.loads(row[0]) if row else None

    def plans_behind(self) -> frozenset[str]:
        """The manifests of the Planning collections in the store that have a commit since the last build read them.

        A commit to a collection moves no freshness key, so an index at the current key can still name an item as it
        was, name one that is gone, or lack a new one. While no build has read any, each one that holds an item is
        named: nothing tells which of its items the index has, and as what. A state that cannot be read raises, for
        that is no answer either.
        """
        from . import record_governance

        now = record_governance.stored_plan_heads(self.vault_root)
        if now is None or self._connect() is None:
            return frozenset()
        read = self.plan_heads()
        if read is None and self.store_unread():
            return record_governance.stored_plans_with_items(self.vault_root)
        read = read or {}
        return frozenset(path for path in now.keys() | read.keys() if now.get(path) != read.get(path))

    def project_registry_hash(self) -> str:
        """Effective project registry this generation's anchors were built from."""
        conn = self._connect()
        if conn is None:
            return ""
        try:
            row = conn.execute(
                "SELECT value FROM index_meta WHERE key = 'project_registry_hash'"
            ).fetchone()
        except sqlite3.Error:
            return ""
        return str(row[0]) if row else ""

    def names_built(self) -> bool:
        """Whether the page-name map holds a row. An index nothing has built holds none and answers every name
        with silence, which a caller that reports "no page" must tell from a name that no page bears.

        A file that does not exist is not built and is not created here: `_connect` would make an empty one in
        the machine-local state root, which a read-side caller must not do."""
        if disabled() or not Path(self.path).exists():
            return False
        conn = self._connect()
        if conn is None:
            return False
        try:
            return conn.execute("SELECT 1 FROM page_names LIMIT 1").fetchone() is not None
        except sqlite3.Error:
            return False

    def pages_behind(self) -> frozenset[str] | None:
        """The pages of a store that a commit changed after the last build read them, whose names this index may
        hold as they were. None when that is unknown: no store, no build since the point is recorded, or more
        commits than one read of the change log takes."""
        from .vault_store import read as store_read

        conn = self._connect()
        row = None if conn is None else conn.execute(
            "SELECT value FROM index_meta WHERE key = 'page_point'").fetchone()
        if row is None or not find_corpus.store_serves(self.vault_root):
            return None
        with store_read.snapshot(self.vault_root) as view:
            changed = view.pages_changed_since(int(row[0]))
        return None if changed is None else changed[1]

    def resolve_names(self, names: Iterable[str]) -> dict[str, tuple[str, ...]]:
        """Map wikilink names to EVERY vault path that bears them.

        The same resolution `_resolve_links` performs at build time, exposed for
        the egress guard: a bare stem out of authored prose is not a
        vault-relative path, and handing one to a release decision returns "no
        decision", which is indistinguishable from "withheld". An indexed lookup
        answers it with no filesystem work.

        Two outcomes that must not be conflated:

        * a name absent from the map resolves to nothing and is simply not in the
          result — it names no page, so there is nothing to decide; and
        * a query that cannot run RAISES. A resolver that answered "no names
          resolved" when it merely failed would remove the filter precisely when
          removing it is least safe, which is the fail-open class the guard exists
          to prevent. The caller decides what a failure means; this method will
          not decide it by returning a plausible-looking empty answer.
        """
        wanted = [normalize(name) for name in names]
        wanted = [name for name in dict.fromkeys(wanted) if name]
        if not wanted:
            return {}
        conn = self._connect()
        if conn is None:
            raise WorkingSetIndexUnavailable(
                "the activation index could not be opened for name resolution"
            )
        out: dict[str, list[str]] = {}
        for start in range(0, len(wanted), 400):
            chunk = wanted[start : start + 400]
            placeholders = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT name, path FROM page_names WHERE name IN ({placeholders}) "
                "ORDER BY name, path",
                chunk,
            ).fetchall()
            for name, path in rows:
                out.setdefault(str(name), []).append(str(path))
        return {name: tuple(paths) for name, paths in out.items()}

    def paths_for_name_prefixes(
        self, prefixes: Iterable[str], *, stamp: str, conventions_hash: str, limit: int,
    ) -> tuple[set[str], bool]:
        """Read bounded hints from one already published name map."""
        paths: set[str] = set()
        if not stamp or disabled() or not self.path.is_file():
            return paths, False
        try:
            with closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=0)) as conn:
                conn.execute("BEGIN")
                if conn.execute("SELECT value FROM index_meta WHERE key = 'freshness_key'").fetchone() != (stamp,):
                    return paths, False
                if conn.execute("SELECT value FROM meta WHERE key = 'conventions_hash'").fetchone() != (conventions_hash,):
                    return paths, False
                complete = True
                # Seek exact names and names followed by whitespace, skipping paths and longer words.
                # NFKC folds the other Unicode space characters to ASCII space.
                bounds = [
                    interval
                    for prefix in sorted(prefixes)
                    for interval in (
                        (prefix, prefix + "!"),
                        *((prefix + chr(mark), prefix + chr(mark + 1)) for mark in (0x85, 0x1680, 0x2028, 0x2029)),
                    )
                ]
                for (encoded,) in conn.execute(
                    """
                    SELECT (
                        SELECT json_group_array(path) FROM (
                            SELECT path FROM page_names
                            WHERE name >= json_extract(wanted.value, '$[0]')
                              AND name < json_extract(wanted.value, '$[1]')
                            LIMIT ?
                        )
                    )
                    FROM json_each(?) AS wanted
                    """,
                    (limit + 1, json.dumps(bounds)),
                ):
                    rows = json.loads(encoded)
                    complete = complete and len(rows) <= limit
                    paths.update(rows[:limit])
        except sqlite3.Error:
            return set(), False
        return paths, complete

    def anchor_rows_by_id(self, anchor_ids: Iterable[str]) -> tuple[tuple[str, str, str], ...] | None:
        """Read the identity, path and kind of the named anchors. None means the projection could not be read."""
        if disabled():
            return ()
        try:
            with closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True, timeout=0)) as conn:
                return tuple(conn.execute(
                    """
                    SELECT anchors.anchor_id, anchors.path, anchors.kind
                    FROM json_each(?) AS wanted
                    JOIN anchors ON anchors.anchor_id = wanted.value
                    """,
                    (json.dumps(list(anchor_ids)),),
                ))
        except sqlite3.Error:
            return None

    def follow_the_vault(self, asked: Callable[[str], bool] | None = None, *, collections: bool = False) -> None:
        """From here on `anchors` of this reader gives each page, or each that `asked` admits, as the vault has it now.

        A request may read an index that the background build has yet to bring to the vault. One read at the request's
        own snapshot compares the signature of every page here. A page that is gone, or is no anchor any more, has no
        row. A changed page and a changed manifest are read again, `READ_AGAIN_MAX` of them at most, and give the row
        its title, status and names; its links trail until the build. What was not read again has no row either. A
        restricted caller's own filter is its `asked`, so no page it may not see takes one of its reads.

        With `collections`, only they are compared: an index at a store's freshness key has every page as it is, but
        that key covers no collection's manifest. The Planning items are always compared (`follow_the_plans`). A project
        that left the registry has no row, and a renamed one has its names of now.
        """
        from . import record_governance

        rows = [
            row for row in self._anchor_rows()
            if row.anchor_id == row.path and (row.kind == "collection" or not collections)
            and (asked is None or asked(row.path))
        ]
        # A manifest that the store holds is signed by its hash (`_collection_candidates`).
        stored = record_governance.stored_manifest_hashes(self.vault_root)
        now = page_signatures(
            self.vault_root, (row.path for row in rows if row.path not in stored), identity=_stored_identity)
        self._moved = {}
        read = 0
        for row in rows:
            signature = stored[row.path] if row.path in stored else now[row.path]
            if row.source_signature == signature:
                continue
            candidate = None
            if signature and read < READ_AGAIN_MAX:
                candidate = self._candidate_now(row, signature)
                read += 1
            self._moved[row.anchor_id] = None if candidate is None else replace(
                row, ref=candidate.ref, title=candidate.title, kind=candidate.kind, lifecycle=candidate.lifecycle,
                signature=candidate.signature, terms=candidate.terms, categories=candidate.categories,
                aliases=candidate.aliases,
                entity_type=candidate.entity_type, relationship=candidate.relationship,
                source_signature=candidate.source_signature,
            )
        if not collections:  # an index of now was built with the projects of now (`working_set_runtime.ensure_index`)
            self._moved |= self._projects_moved()
        try:
            self._moved |= self._plans_now()
        except Exception:  # noqa: BLE001 - what cannot be compared is left out, and the pages still answer
            log.warning("the Planning items could not be compared with the vault, so recall names none", exc_info=True)
            self._moved |= {row.anchor_id: None for row in self._anchor_rows() if row.kind == PLAN_ANCHOR_KIND}

    def _projects_moved(self) -> dict[str, AnchorRow | None]:
        """The rows of the projects that the registry names otherwise than the last build; None for one that left it."""
        rows = [row for row in self._anchor_rows() if row.kind == PROJECT_ANCHOR_KIND]
        now = projects_now(self.vault_root) if rows else {}
        moved: dict[str, AnchorRow | None] = {}
        for row in rows:
            project = now.get(row.anchor_id)
            if project is None:
                moved[row.anchor_id] = None
            elif project.signature != row.signature:
                moved[row.anchor_id] = replace(
                    row, title=project.title, signature=project.signature, terms=project.terms, aliases=project.aliases,
                )
        return moved

    def follow_the_plans(self, asked: Collection[str] | None = None) -> None:
        """From here on `anchors` of this reader gives each Planning item as it is now, by the store.

        An item that changed has its title and state of now. One that is gone or archived has no row. A new one has
        none until the build. In a vault of files, one whose own page changed has none until then either; of these
        only the anchors `asked` are looked at. Raises when the items cannot be compared.
        """
        self._moved = self._plans_now(asked)

    def _plans_now(self, asked: Collection[str] | None = None) -> dict[str, AnchorRow | None]:
        """The rows of the Planning items that changed since the last build, by anchor id; None for one to leave out."""
        from . import planning_values, record_governance, structured_collections

        moved: dict[str, AnchorRow | None] = {}
        if not find_corpus.store_serves(self.vault_root):
            paged = [
                row for row in self._anchor_rows()
                if row.kind == PLAN_ANCHOR_KIND and row.ref and (asked is None or row.anchor_id in asked)
                and not row.anchor_id.startswith(plan_anchor_id(row.ref, ""))  # that one's page is the plan's own
            ]
            now = page_signatures(self.vault_root, (row.ref for row in paged))
            return {row.anchor_id: None for row in paged if not row.source_signature.endswith(f":{now[row.ref]}")}
        classes = planning_values.PlanningValues(self.vault_root, server_side=True)
        for path in sorted(self.plans_behind()):
            named = []
            for row in self._anchor_rows():
                if row.kind == PLAN_ANCHOR_KIND and row.anchor_id.startswith(plan_anchor_id(path, "")):
                    item = structured_collections.parse_plan_ref(row.row_ref) if row.row_ref else None
                    named.append((row, item[1] if item is not None else row.ref or ""))
            now = record_governance.stored_plan_items(
                self.vault_root, path, {name: row.source_signature.rpartition(":")[2] for row, name in named})
            for row, name in named:
                version, values = now.get(name, ("", None))
                if version and values is None:
                    continue  # the item is as the build read it
                title = str((values or {}).get("title") or "").strip()
                # Only a build reads the links of a title as the caller may see them.
                # nosemgrep: ep-word-literal -- lifecycle is Planning's fixed set, not a vocabulary
                if values is None or not title or "[[" in title or values.get("lifecycle") != "active":
                    moved[row.anchor_id] = None
                    continue
                candidate = _plan_candidate(
                    values, title, classes, anchor_id=row.anchor_id, path=row.path, ref=row.ref, row_ref=row.row_ref,
                    source_signature=f"{row.source_signature.rpartition(':')[0]}:{version}",
                )
                moved[row.anchor_id] = replace(
                    row, title=candidate.title, lifecycle=candidate.lifecycle, signature=candidate.signature,
                    terms=candidate.terms, source_signature=candidate.source_signature,
                )
        return moved

    def _candidate_now(self, row: AnchorRow, signature: str) -> _Candidate | None:
        """What the page or manifest of `row` makes as it reads now; None when it is no anchor or cannot be read."""
        from . import (
            activation_conventions,
            recall_policy,
            record_governance,
            structured_collections,
        )
        from .cli_ops import OpError
        from .collection_store.connection import CollectionStoreError

        if row.kind == "collection":
            try:
                manifest, _text = record_governance.manifest_now(self.vault_root, row.path)
            except (structured_collections.CollectionError, CollectionStoreError, OpError, OSError):
                return None
            if str(getattr(manifest, "semantic_profile", "") or "") != "records":
                return None
            return _collection_candidate(manifest, row.path, signature)
        path = self.vault_root / row.path
        page = None if recall_policy.is_structured_only_path(self.vault_root, row.path) else find_corpus.CACHE.get(
            path, self.vault_root)
        if page is None:
            return None
        conventions = activation_conventions.load_conventions(self.vault_root).conventions
        entry = _page_entry(
            path, row.path, page, conventions=conventions,
            filler=activation_conventions.shipped_conventions().conventions.referential_filler,
        ).anchor
        if entry is None:
            return None
        (candidate,), _owners = _finalize_anchor_aliases([entry], stopwords=conventions.stopwords)
        # Only a build, which sees every anchor, can admit a name that it derives from a title.
        aliases = tuple(name for name in candidate.aliases if name in entry["aliases"] or name in row.aliases)
        return replace(candidate, aliases=aliases, source_signature=signature)

    def anchors(self) -> tuple[AnchorRow, ...]:
        """Every anchor row, each as `follow_the_vault` found it if this reader was told to follow."""
        rows = self._anchor_rows()
        if not self._moved:
            return rows
        return tuple(now for row in rows if (now := self._moved.get(row.anchor_id, row)) is not None)

    def _anchor_rows(self) -> tuple[AnchorRow, ...]:
        """Every stored anchor row, copy-on-write cached on the sidecar's write token."""
        conn = self._connect()
        if conn is None:
            return ()
        token = sidecar_store.read_meta_token(conn)
        with _CACHE_LOCK:
            cached = _ROW_CACHE.get(self.path)
            if cached is not None and cached[0] == token:
                return cached[1]
        rows = self._read_rows(conn)
        try:
            found = conn.execute(
                "SELECT value FROM index_meta WHERE key = 'learned_alias_rejected'"
            ).fetchone()
            rejected = int(found[0]) if found else 0
        except (sqlite3.Error, ValueError, TypeError):
            rejected = 0
        with _CACHE_LOCK:
            _ROW_CACHE[self.path] = (token, rows)
            _REJECTED_CACHE[self.path] = (token, rejected)
        return rows

    def learned_aliases_rejected(self) -> int:
        """How many `learned_aliases` entries the last build skipped, as of the
        rows `anchors()` last served. No read of its own."""
        with _CACHE_LOCK:
            cached = _REJECTED_CACHE.get(self.path)
        return cached[1] if cached is not None else 0

    def _read_rows(self, conn: sqlite3.Connection) -> tuple[AnchorRow, ...]:
        aliases: dict[str, list[str]] = {}
        for anchor_id, alias in conn.execute(
            "SELECT anchor_id, alias FROM anchor_aliases ORDER BY anchor_id, alias"
        ):
            aliases.setdefault(anchor_id, []).append(alias)
        categories: dict[str, list[str]] = {}
        for anchor_id, category in conn.execute(
            "SELECT anchor_id, category FROM anchor_categories ORDER BY anchor_id, category"
        ):
            categories.setdefault(anchor_id, []).append(category)
        entity_types = dict(
            conn.execute("SELECT anchor_id, entity_type FROM anchor_entity_types").fetchall()
        )
        relationships = dict(
            conn.execute("SELECT anchor_id, relationship FROM anchor_relationships").fetchall()
        )
        row_refs = dict(conn.execute("SELECT anchor_id, row_ref FROM anchor_rows").fetchall())
        terms: dict[str, list[str]] = {}
        for anchor_id, term in conn.execute(
            "SELECT anchor_id, term FROM anchor_term_rows ORDER BY anchor_id, term"
        ):
            terms.setdefault(anchor_id, []).append(term)
        links: dict[str, list[tuple[str, str, str]]] = {}
        for anchor_id, other, relation, direction in conn.execute(
            "SELECT anchor_id, other_path, relation_type, direction FROM anchor_links "
            "ORDER BY anchor_id, other_path, relation_type, direction"
        ):
            links.setdefault(anchor_id, []).append((other, relation, direction))
        anchor_paths = frozenset(
            str(row[0]) for row in conn.execute("SELECT path FROM anchors")
        )
        out: list[AnchorRow] = []
        for anchor_id, path, ref, title, kind, lifecycle, signature, source_signature in conn.execute(
            "SELECT anchor_id, path, ref, title, kind, lifecycle, signature, source_signature FROM anchors "
            "ORDER BY anchor_id"
        ):
            out.append(
                AnchorRow(
                    anchor_id=anchor_id,
                    path=path,
                    ref=ref,
                    title=title,
                    kind=kind,
                    lifecycle=lifecycle,
                    signature=signature,
                    aliases=tuple(aliases.get(anchor_id, ())),
                    terms=tuple(terms.get(anchor_id, ())),
                    categories=tuple(categories.get(anchor_id, ())),
                    links=tuple(links.get(anchor_id, ())),
                    anchor_neighbourhood=frozenset(
                        other
                        for other, relation, _direction in links.get(anchor_id, ())
                        if relation not in _NON_NEIGHBOUR_RELATIONS
                    )
                    & anchor_paths,
                    entity_type=str(entity_types.get(anchor_id) or ""),
                    relationship=str(relationships.get(anchor_id) or ""),
                    row_ref=str(row_refs.get(anchor_id) or ""),
                    source_signature=source_signature,
                )
            )
        return tuple(out)

    def term_anchor_counts(self) -> dict[str, int]:
        """How many anchors' own title/alias names each folded term, by term.

        Read fresh from the sidecar rather than cached: it is small (bounded by
        the anchor set's distinct title/alias vocabulary) and read once per
        `activate_context` call, unlike `anchors()`, which every candidate-
        generation pass over every row would otherwise re-query per row.
        """
        conn = self._connect()
        if conn is None:
            return {}
        try:
            rows = conn.execute("SELECT term, anchor_count FROM term_anchor_counts").fetchall()
        except sqlite3.Error:
            return {}
        return {str(term): int(count) for term, count in rows}

    def vector_matrix(self, fingerprint: str | None) -> tuple[tuple[str, ...], Any]:
        """Anchor ids and their L2-normalised signature matrix, for `fingerprint`.

        Read once per write token and shared read-only. Empty, `((), None)`,
        when no vectors exist or another encoder made them: two vector spaces
        never meet, and a background pass re-embeds under the new one.
        """
        if fingerprint is None:
            return (), None
        stored_fingerprint, ids, matrix = self._matrix_entry()
        if matrix is None or stored_fingerprint != fingerprint:
            return (), None
        return ids, matrix

    def vector_fingerprint(self) -> str | None:
        """The fingerprint the stored signature vectors were made under, or None
        when there are none. Read from the same cached entry as the matrix."""
        stored_fingerprint, _ids, matrix = self._matrix_entry()
        return stored_fingerprint if matrix is not None else None

    def _matrix_entry(self) -> tuple[str | None, tuple[str, ...], Any]:
        conn = self._connect()
        if conn is None:
            return None, (), None
        token = sidecar_store.read_meta_token(conn)
        with _CACHE_LOCK:
            cached = _MATRIX_CACHE.get(self.path)
        if cached is not None and cached[0] == token:
            return cached[1]
        entry = self._read_matrix(conn)
        with _CACHE_LOCK:
            _MATRIX_CACHE[self.path] = (token, entry)
        return entry

    def _read_matrix(self, conn: sqlite3.Connection) -> tuple[str | None, tuple[str, ...], Any]:
        # One read snapshot for the fingerprint and the rows: a writer that
        # re-embeds under another encoder between two autocommit reads would
        # otherwise hand this reader its vectors under the old fingerprint.
        own = not conn.in_transaction
        if own:
            conn.execute("BEGIN")
        try:
            stored = conn.execute(
                "SELECT value FROM index_meta WHERE key = 'activation_encoder_fingerprint'"
            ).fetchone()
            rows = conn.execute(
                "SELECT anchor_id, vector FROM anchor_vectors ORDER BY anchor_id"
            ).fetchall()
        finally:
            if own:
                conn.rollback()
        if stored is None or not rows:
            return (str(stored[0]) if stored else None), (), None
        import numpy as np

        vectors = [(str(anchor_id), np.frombuffer(blob, dtype=np.float32)) for anchor_id, blob in rows]
        width = vectors[0][1].shape[0]
        kept = [(anchor_id, vector) for anchor_id, vector in vectors if vector.shape[0] == width]
        matrix = np.vstack([vector for _anchor_id, vector in kept]).astype(np.float32)
        matrix = matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
        matrix.setflags(write=False)
        return str(stored[0]), tuple(anchor_id for anchor_id, _vector in kept), matrix

    def vectors(self) -> dict[str, Any]:
        """Signature embeddings, or `{}` when the backend produced none."""
        conn = self._connect()
        if conn is None:
            return {}
        rows = conn.execute("SELECT anchor_id, vector FROM anchor_vectors").fetchall()
        if not rows:
            return {}
        import numpy as np

        return {
            anchor_id: np.frombuffer(blob, dtype=np.float32)
            for anchor_id, blob in rows
        }

    # -- writes ------------------------------------------------------------- #

    def rebuild(self, *, freshness_stamp: str | None = None, load_encoder: bool = False) -> dict[str, Any]:
        """Derive every anchor from the vault, reading every page, and replace
        the catalogue.

        `load_encoder` is for a background pass only: it may load a cold
        activation encoder to embed signatures. Without it, signatures are
        embedded only by an encoder that is already resident, a bounded number
        per pass (`INLINE_VECTOR_ENCODE_LIMIT`), so a request thread never loads
        a model and never pays for a whole catalogue.
        """
        return self._write(full=True, freshness_stamp=freshness_stamp, load_encoder=load_encoder)

    def update(self, *, freshness_stamp: str | None = None, load_encoder: bool = False) -> dict[str, Any]:
        """Bring the catalogue to the current vault state, bumping only on change.

        A page this process walked before and whose stat has not moved since
        is not read again (`_walk_page_entries`); in store mode only the pages
        that the store's change log names are listed again (`_kb_corpus`). The
        build is diffed against the rows this process last left in the sidecar
        (`_AppliedCatalogue`), not read back, and only rows that differ are
        written. The rows are read whole on the first write in a process, after
        another writer or a wipe, and on a project-registry change. Also brings the signature vectors up to date, re-embedding only the
        anchors whose signature changed (see `rebuild` for `load_encoder`).

        In store mode an update that finds nothing it reads has moved reads nothing again and only
        records the new freshness key (`_carry_unchanged`).
        """
        return self._write(full=False, freshness_stamp=freshness_stamp, load_encoder=load_encoder)

    def _write(
        self, *, full: bool, freshness_stamp: str | None = None, load_encoder: bool = False
    ) -> dict[str, Any]:
        foreground_priority.check_cancelled()
        if disabled():
            return {"anchors": 0, "generation": 0, "disabled": True}
        conn = self._connect()
        if conn is None:
            return {"anchors": 0, "generation": 0, "unavailable": True}
        from .governance import principal

        # A writer may reuse this connection after a governed registry edit.
        self._ensure_schema(conn)
        from . import project_keys

        # Bind the published identity to exactly the snapshot that derives the
        # anchors, even if YAML changes again during the background walk.
        project_registry = project_keys.load_project_registry(self.vault_root)
        if not full:
            carried = self._carry_unchanged(
                conn, project_registry, freshness_stamp, load_encoder=load_encoder
            )
            if carried is not None:
                return carried
        found = _begin_discovery(self.vault_root)
        observed: dict[str, Any] = {}
        # Shared inputs derive from the owner; external serves apply caller authorization.
        with principal.owner_local_producer(self.vault_root, "working_set_index"):
            candidates, edges, page_names, term_counts = self._collect(
                project_registry=project_registry, reuse=not full, observed=observed
            )
        foreground_priority.check_cancelled()
        build = _BuiltCatalogue.of(candidates, edges, page_names, term_counts)
        registry_moved = self.project_registry_hash() != project_registry.content_hash
        # A rebuild and a project-registry change diff against the rows as stored, never the kept ones.
        base = None if full or registry_moved else self._applied(sidecar_store.read_meta_token(conn))
        if base is None:
            base = self._stored_catalogue(conn)
        diff = _catalogue_diff(base, build)
        changed = full or registry_moved or not diff.empty
        plan = self._plan_vectors(conn, candidates, load_encoder=load_encoder)
        log_entry = log_entry_at(self.vault_root, freshness_stamp)
        # Cancellation ends preparation, never an open publication transaction.
        foreground_priority.check_cancelled()
        if not changed and plan is not None and plan.changed:
            # The catalogue did not move but its vectors did: an encoder became
            # resident, changed, or caught up on a bounded inline pass.
            try:
                conn.execute("BEGIN IMMEDIATE")
                current = sidecar_store.read_meta_token(conn) == base.token
                self._apply_vectors(conn, plan, base=plan.stored if current else None)
                _record_state(conn, freshness_stamp, log_entry)
                _record_discovery(conn, found)
                generation = sidecar_store.bump_meta(conn, "generation")
                vector_token = sidecar_store.read_meta_token(conn)
                conn.commit()
            except sqlite3.Error:
                conn.rollback()
                self._forget_build()
                log.warning("activation index vector write failed", exc_info=True)
                return {"anchors": base.anchor_count, "generation": 0, "unavailable": True}
            if current:
                # Only the vectors moved, so the catalogue rows are the ones diffed against.
                self._keep_applied(replace(base, token=vector_token))
                self._remember_build(vector_token, observed, plan, candidates)
            else:
                self._forget_build()
            _publish_pending_manifests(self.vault_root, generation, token=vector_token)
            return {"anchors": base.anchor_count, "generation": generation, "vectors": len(plan.rows)}
        if not changed:
            unchanged_token, report = self._settle_unchanged(conn, base, freshness_stamp, found)
            if unchanged_token == base.token:
                self._remember_build(unchanged_token, observed, plan, candidates)
            else:
                self._forget_build()
            return report
        try:
            conn.execute("BEGIN IMMEDIATE")
            current = sidecar_store.read_meta_token(conn) == base.token
            if not current:
                # Another writer committed since the rows were read: diff
                # against what it left, never against the earlier read.
                held = self._applied(sidecar_store.read_meta_token(conn))
                base = held if held is not None and not (full or registry_moved) else self._stored_catalogue(conn)
                diff = _catalogue_diff(base, build)
            fts_rowids = self._apply_catalogue(conn, base, diff)
            if plan is None:
                conn.execute("DELETE FROM anchor_vectors")
                conn.execute("DELETE FROM index_meta WHERE key = 'activation_encoder_fingerprint'")
            else:
                self._apply_vectors(conn, plan, base=plan.stored if current else None)
            _record_state(conn, freshness_stamp, log_entry)
            _record_discovery(conn, found)
            conn.execute(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES "
                "('learned_alias_rejected', ?)",
                (str(sum(candidate.learned_rejected for candidate in candidates)),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES "
                "('project_registry_hash', ?)",
                (project_registry.content_hash,),
            )
            generation = sidecar_store.bump_meta(conn, "generation")
            # The whole token, inside the same transaction that bumped it: the
            # registry is keyed on the sidecar that issued a generation, and
            # `bump_meta` returns only the number.
            written_token = sidecar_store.read_meta_token(conn)
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            self._forget_build()
            log.warning("activation index write failed", exc_info=True)
            return {"anchors": 0, "generation": 0, "unavailable": True}
        self._keep_applied(build.applied(written_token, len(candidates), fts_rowids))
        self._remember_build(written_token, observed, plan, candidates)
        with _CACHE_LOCK:
            _ROW_CACHE.pop(self.path, None)
        _publish_pending_manifests(self.vault_root, generation, token=written_token)
        return {"anchors": len(candidates), "generation": generation}

    def _applied(self, token: tuple[int, int, int]) -> _AppliedCatalogue | None:
        """The catalogue rows this process last left in this sidecar, while its token is still `token`."""
        with _CACHE_LOCK:
            held = _APPLIED.get(self.path)
        return held if held is not None and held.token == token else None

    def _keep_applied(self, applied: _AppliedCatalogue) -> None:
        with _CACHE_LOCK:
            _APPLIED[self.path] = applied

    def _forget_build(self) -> None:
        with _CACHE_LOCK:
            _BUILT.pop(self.path, None)

    def _remember_build(
        self,
        token: tuple[int, int, int],
        observed: Mapping[str, Any],
        plan: _VectorPlan | None,
        candidates: Sequence[_Candidate],
    ) -> None:
        """Hold what this write read as `_BuildInputs` at `token`; hold nothing when it cannot vouch for it.

        A walk that did not run in store mode has no listing for the change log to be read from, and a page
        that came from a file the store does not own is an input the log never names.
        """
        listing = observed.get("listing")
        if listing is None or observed["unowned"] or "collections" not in observed:
            self._forget_build()
            return
        vectors = None
        if plan is not None:
            vectors = (plan.fingerprint, all(c.anchor_id in plan.rows for c in candidates if c.signature))
        built = _BuildInputs(
            token=token,
            context=observed["context"],
            semantic_registry=observed["semantic_registry"],
            collections=observed["collections"],
            listing=listing,
            vectors=vectors,
        )
        with _CACHE_LOCK:
            _BUILT[self.path] = built
            _BUILT.move_to_end(self.path)
            while len(_BUILT) > MANIFEST_REGISTRY_VAULTS:
                _BUILT.popitem(last=False)

    def _settle_unchanged(
        self, conn: sqlite3.Connection, base: _AppliedCatalogue, freshness_stamp: str | None, found: _Discovery
    ) -> tuple[tuple[int, int, int], dict[str, Any]]:
        """Record the freshness key of an update that found the catalogue as `base` left it, and publish.

        The vault did not move, so the rows and the generation must not either; only the stamp advances, so
        the next request stops asking. Returns the sidecar's token after it and the update's report.
        """
        self._stamp(conn, freshness_stamp, found)
        token = sidecar_store.read_meta_token(conn)
        if token == base.token:
            self._keep_applied(base)
        # Published even here: this update DID re-read the manifests, so the
        # registry entry for this generation is current whether or not the
        # generation moved.
        _publish_pending_manifests(self.vault_root, token[1], token=token)
        return token, {"anchors": base.anchor_count, "generation": token[1], "unchanged": True}

    def _carry_unchanged(
        self,
        conn: sqlite3.Connection,
        project_registry: Any,
        freshness_stamp: str | None,
        *,
        load_encoder: bool,
    ) -> dict[str, Any] | None:
        """The report of an update that read nothing again because nothing it reads has moved, else None.

        In store mode most commits that move the store revision, which the freshness key is made of, change
        no knowledge-base page, and a collection commit itself moves no revision. A build that finds the
        rows as they are costs a walk of the whole corpus. This update asks the change log which pages
        commits named since the last write (`_patched_listing`) and, when it names none this walk lists,
        checks the rest of what that write read (`_BuildInputs`) and only stamps the new key. It leaves the
        generation as it is, so the owner map keyed on it is not built again. A None return means some
        input moved or cannot be checked cheaply, and the caller does the whole update.
        """
        from . import activation_conventions, semantic_language_registry
        from .governance import principal

        with _CACHE_LOCK:
            held = _BUILT.get(self.path)
        token = sidecar_store.read_meta_token(conn)
        base = self._applied(token)
        if held is None or base is None or held.token != token:
            return None
        root = self.vault_root
        if self.project_registry_hash() != project_registry.content_hash or not find_corpus.store_serves(root):
            return None
        if not self._vectors_settled(held, load_encoder):
            return None
        conventions = activation_conventions.load_conventions(root).conventions
        if (
            _walk_context(conventions) != held.context
            or semantic_language_registry.load_registry(root) != held.semantic_registry
        ):
            return None
        point = _store_point(root)
        patched = _patched_listing(root, held.listing, _kb_walk_member(conventions.skip_folders))
        if patched is None or patched[2]:
            return None
        listing = patched[0]
        found = _begin_discovery(root, page_point=point)
        with principal.owner_local_producer(root, "working_set_index"):
            collections = _collection_candidates(root, carried=self._carried_candidates)
        foreground_priority.check_cancelled()
        # The same sidecar still: another writer's commit during the reads above is not covered by them.
        if collections != held.collections or sidecar_store.read_meta_token(conn) != token:
            return None
        settled, report = self._settle_unchanged(conn, base, freshness_stamp, found)
        if settled != token:
            self._forget_build()
            return report
        with _CACHE_LOCK:
            if _BUILT.get(self.path) is held:  # a write that ran meanwhile left a memo of its own
                _BUILT[self.path] = replace(held, listing=listing)
                _BUILT.move_to_end(self.path)
        # The next walk reads the change log from here, not from the point it last ended on.
        with _PAGE_MEMO_LOCK:
            walked = _PAGE_MEMO.get(_vault_key(root))
            if walked is not None and walked[2] is held.listing:
                _PAGE_MEMO[_vault_key(root)] = (walked[0], walked[1], listing)
        return report

    @staticmethod
    def _vectors_settled(held: _BuildInputs, load_encoder: bool) -> bool:
        """Whether `_plan_vectors` over the same anchors would leave the stored vectors as they are.

        With embeddings off it plans nothing. With them on, anchors whose signature digest is unchanged keep
        their vectors, and anchors without one are encoded only by a resident encoder, or by one this update
        may load: so the stored ones are settled when every anchor has its vector and the resident encoder
        is none or the one that made them, or when none is resident and this update may not load one.
        """
        if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
            return True
        if held.vectors is None:
            return False
        space, complete = held.vectors
        try:
            from . import embeddings

            resident = embeddings.activation_fingerprint()
        except Exception:  # noqa: BLE001 - the vector lane is optional by contract
            return False
        if complete:
            return resident is None or resident == space
        return resident is None and not load_encoder

    @staticmethod
    def _apply_catalogue(
        conn: sqlite3.Connection, base: _AppliedCatalogue, diff: _CatalogueDiff
    ) -> dict[str, int] | None:
        """Write `diff` inside the caller's transaction; the term-index rowid of every anchor after it,
        or None without FTS5."""
        dropped = [(anchor_id,) for anchor_id in diff.dropped]
        for table, _columns in _ANCHOR_TABLES:
            if dropped:
                conn.executemany(f"DELETE FROM {table} WHERE anchor_id = ?", dropped)
        for position, (table, columns) in enumerate(_ANCHOR_TABLES):
            if len(columns) == 1:
                rows = [(anchor_id, value) for anchor_id, own in diff.written.items() for value in own[position]]
            else:
                rows = [(anchor_id, *value) for anchor_id, own in diff.written.items() for value in own[position]]
            if rows:
                conn.executemany(
                    f"INSERT INTO {table} (anchor_id, {', '.join(columns)}) "
                    f"VALUES ({', '.join('?' * (len(columns) + 1))})",
                    rows,
                )
        if diff.names_dropped:
            conn.executemany("DELETE FROM page_names WHERE name = ?", [(name,) for name in diff.names_dropped])
        if diff.names_added:
            conn.executemany("INSERT INTO page_names (name, path) VALUES (?, ?)", diff.names_added)
        if diff.counts_removed:
            conn.executemany(
                "DELETE FROM term_anchor_counts WHERE term = ?", [(term,) for term in diff.counts_removed]
            )
        if diff.counts_written:
            conn.executemany(
                "INSERT OR REPLACE INTO term_anchor_counts (term, anchor_count) VALUES (?, ?)",
                diff.counts_written,
            )
        if base.fts_terms is None:
            return None
        if diff.fts_removed:
            conn.executemany("DELETE FROM anchor_terms WHERE rowid = ?", [(rowid,) for rowid in diff.fts_removed])
        rowids = dict(base.fts_rowids)
        for anchor_id in diff.fts_stale:
            del rowids[anchor_id]
        for terms, anchor_id in diff.fts_added:
            # One statement each: the new row's rowid is what a later update deletes it by.
            rowids[anchor_id] = conn.execute(
                "INSERT INTO anchor_terms (terms, anchor_id) VALUES (?, ?)", (terms, anchor_id)
            ).lastrowid
        return rowids

    def _carried_candidates(self, manifest_paths: Collection[str]) -> list[_Candidate]:
        """The collection and Planning item anchors this index last built for `manifest_paths`, unchanged.

        For store collections that a build cannot read now: they keep what recall offered for them instead of
        leaving it, and the next build that reads the store replaces them.
        """
        conn = self._connect()
        if conn is None or not manifest_paths:
            return []
        own = not conn.in_transaction
        if own:
            conn.execute("BEGIN")  # one snapshot for the anchors and their aliases, categories and terms
        try:
            return self._carried_rows(conn, manifest_paths)
        finally:
            if own:
                conn.rollback()

    def _carried_rows(self, conn: sqlite3.Connection, manifest_paths: Collection[str]) -> list[_Candidate]:
        wanted = set(manifest_paths)
        prefixes = tuple(plan_anchor_id(path, "") for path in wanted)
        rows = [
            row for row in conn.execute(
                "SELECT anchor_id, path, ref, title, kind, lifecycle, signature, source_signature FROM anchors "
                "WHERE kind IN ('collection', 'plan')"
            )
            if row[0] in wanted or row[0].startswith(prefixes)
        ]
        if not rows:
            return []
        ids = [row[0] for row in rows]
        marks = ", ".join("?" * len(ids))

        def grouped(table: str, column: str) -> dict[str, tuple[str, ...]]:
            out: dict[str, list[str]] = {}
            for anchor_id, value in conn.execute(
                f"SELECT anchor_id, {column} FROM {table} WHERE anchor_id IN ({marks})", ids
            ):
                out.setdefault(anchor_id, []).append(value)
            return {key: tuple(values) for key, values in out.items()}

        aliases = grouped("anchor_aliases", "alias")
        categories = grouped("anchor_categories", "category")
        terms = grouped("anchor_term_rows", "term")
        row_refs = grouped("anchor_rows", "row_ref")
        return [
            _Candidate(
                anchor_id=anchor_id, path=path, ref=ref, title=title, kind=kind, lifecycle=lifecycle,
                signature=signature, aliases=aliases.get(anchor_id, ()), terms=terms.get(anchor_id, ()),
                categories=categories.get(anchor_id, ()), source_signature=source_signature,
                row_ref=next(iter(row_refs.get(anchor_id, ())), ""),
            )
            for anchor_id, path, ref, title, kind, lifecycle, signature, source_signature in rows
        ]

    def _stored_catalogue(self, conn: sqlite3.Connection) -> _AppliedCatalogue:
        """The digests of every catalogue row as stored, and the token they were stored under,
        read in one snapshot (inside the caller's transaction when it has one).

        A read of its own snapshot yields between the tables: it holds no lock that a writer or a request
        waits on. Inside the caller's transaction it never does, because the write lock is held there."""
        own = not conn.in_transaction
        if own:
            conn.execute("BEGIN")
        try:
            token = sidecar_store.read_meta_token(conn)
            grouped: dict[str, list[set[Any]]] = {}
            for position, (table, columns) in enumerate(_ANCHOR_TABLES):
                if own:
                    foreground_priority.yield_in_bulk()
                single = len(columns) == 1
                for row in conn.execute(f"SELECT anchor_id, {', '.join(columns)} FROM {table}"):
                    own_rows = grouped.get(row[0])
                    if own_rows is None:
                        own_rows = grouped[row[0]] = [set() for _table in _ANCHOR_TABLES]
                    own_rows[position].add(row[1] if single else row[1:])
            if own:
                foreground_priority.yield_in_bulk()
            names: dict[str, set[str]] = {}
            for name, path in conn.execute("SELECT name, path FROM page_names"):
                names.setdefault(name, set()).add(path)
            counts = dict(conn.execute("SELECT term, anchor_count FROM term_anchor_counts"))
            if own:
                foreground_priority.yield_in_bulk()
            fts_terms: dict[str, str] | None = {}
            fts_rowids: dict[str, int] = {}
            extra: list[int] = []
            try:
                for rowid, anchor_id, terms in conn.execute(
                    "SELECT rowid, anchor_id, terms FROM anchor_terms ORDER BY rowid"
                ):
                    if anchor_id in fts_rowids:
                        extra.append(rowid)
                    else:
                        fts_rowids[anchor_id] = rowid
                        fts_terms[anchor_id] = terms
            except sqlite3.Error:
                fts_terms, fts_rowids, extra = None, {}, []
        finally:
            if own:
                conn.rollback()
        return _AppliedCatalogue(
            token=token,
            anchors={
                anchor_id: hash(tuple(frozenset(rows) for rows in own_rows)) for anchor_id, own_rows in grouped.items()
            },
            anchor_count=sum(1 for own_rows in grouped.values() if own_rows[0]),
            page_names={name: hash(frozenset(paths)) for name, paths in names.items()},
            term_counts=counts,
            fts_terms=None if fts_terms is None else _digests(fts_terms),
            fts_rowids=fts_rowids,
            fts_extra=tuple(extra),
        )

    def _plan_vectors(
        self, conn: sqlite3.Connection, candidates: Sequence[_Candidate], *, load_encoder: bool
    ) -> _VectorPlan | None:
        """The signature vectors this write should leave, encoding only what changed.

        A stored vector is reused when its anchor's signature digest is
        unchanged and the encoder in use made it. Without a resident encoder
        (and no leave to load one) nothing is encoded: unchanged anchors keep
        their vectors and changed ones lose theirs. A resident encoder other
        than the one the vectors were made with is treated the same way on an
        inline pass in a managed runtime: it never starts its own vector space
        there, because a bounded inline pass would leave a partial population
        for the band to calibrate on, and the runtime schedules the background
        pass that re-embeds everything under it. Nothing schedules that pass in
        an unmanaged runtime, so there a changed encoder is a first population:
        the stale rows go and the bounded inline fill takes over, still with a
        resident model only. None when embeddings are off, which leaves no
        vectors at all.
        """
        if os.environ.get("EVERMATTER_DISABLE_EMBEDDINGS"):
            return None
        stored = {
            str(anchor_id): (str(digest), bytes(blob))
            for anchor_id, digest, blob in conn.execute(
                "SELECT anchor_id, signature_digest, vector FROM anchor_vectors"
            )
        }
        row = conn.execute(
            "SELECT value FROM index_meta WHERE key = 'activation_encoder_fingerprint'"
        ).fetchone()
        stored_fingerprint = str(row[0]) if row else None
        wanted = {
            candidate.anchor_id: _signature_digest(candidate.signature)
            for candidate in candidates
            if candidate.signature
        }
        try:
            from . import embeddings

            fingerprint = embeddings.activation_fingerprint()
        except Exception:  # noqa: BLE001 - the vector lane is optional by contract
            log.info("activation index: encoder state unavailable", exc_info=True)
            return _VectorPlan(rows={}, fingerprint=None, changed=bool(stored), stored=stored)

        def reusable(space: str | None) -> dict[str, tuple[str, bytes]]:
            if space is None or space != stored_fingerprint:
                return {}
            return {
                anchor_id: stored[anchor_id]
                for anchor_id, digest in wanted.items()
                if anchor_id in stored and stored[anchor_id][0] == digest
            }

        if (
            not load_encoder
            and fingerprint is not None
            and stored_fingerprint not in (None, fingerprint)
            and _runtime_managed()
        ):
            keep = reusable(stored_fingerprint)
            space = stored_fingerprint if keep else None
            return _VectorPlan(
                rows=keep,
                fingerprint=space,
                changed=keep != stored or space != stored_fingerprint,
                stored=stored,
            )
        keep = reusable(fingerprint or stored_fingerprint)
        missing = [c for c in candidates if c.signature and c.anchor_id not in keep]
        new: dict[str, tuple[str, bytes]] = {}
        if missing:
            try:
                if fingerprint is None and load_encoder:
                    foreground_priority.check_cancelled()
                    embeddings.get_activation_model()
                    fingerprint = embeddings.activation_fingerprint()
                    keep = reusable(fingerprint)
                    missing = [c for c in candidates if c.signature and c.anchor_id not in keep]
                if missing and fingerprint is not None:
                    foreground_priority.check_cancelled()
                    batch = missing if load_encoder else missing[:INLINE_VECTOR_ENCODE_LIMIT]
                    import numpy as np

                    texts = [c.signature for c in batch]
                    # A request thread's pass uses a resident model or none: the
                    # reaper may unload it between the residency check and here.
                    matrix = (
                        embeddings.embed_activation_passages(texts)
                        if load_encoder
                        else embeddings.embed_activation_passages_if_loaded(texts)
                    )
                    foreground_priority.check_cancelled()
                    if matrix is not None and embeddings.activation_fingerprint() == fingerprint:
                        new = {
                            c.anchor_id: (wanted[c.anchor_id], np.asarray(vector, dtype=np.float32).tobytes())
                            for c, vector in zip(batch, matrix, strict=True)
                        }
            except Exception:  # noqa: BLE001 - the vector lane is optional by contract
                log.info("activation index: signature embeddings unavailable", exc_info=True)
        rows = {**keep, **new}
        space = fingerprint if fingerprint is not None else stored_fingerprint
        if not rows:
            space = None
        changed = rows != stored or space != stored_fingerprint
        return _VectorPlan(rows=rows, fingerprint=space, changed=changed, stored=stored)

    def _apply_vectors(
        self,
        conn: sqlite3.Connection,
        plan: _VectorPlan,
        *,
        base: Mapping[str, tuple[str, bytes]] | None = None,
    ) -> None:
        """Leave exactly `plan.rows`, writing only what differs from `base`, the
        rows known to be stored; all of them when that is not known."""
        if base is None:
            conn.execute("DELETE FROM anchor_vectors")
            base = {}
        conn.executemany(
            "DELETE FROM anchor_vectors WHERE anchor_id = ?",
            [(anchor_id,) for anchor_id, row in base.items() if plan.rows.get(anchor_id) != row],
        )
        conn.executemany(
            "INSERT INTO anchor_vectors (anchor_id, signature_digest, vector) VALUES (?, ?, ?)",
            [
                (anchor_id, digest, blob)
                for anchor_id, (digest, blob) in plan.rows.items()
                if base.get(anchor_id) != (digest, blob)
            ],
        )
        if plan.fingerprint is None:
            conn.execute("DELETE FROM index_meta WHERE key = 'activation_encoder_fingerprint'")
        else:
            conn.execute(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('activation_encoder_fingerprint', ?)",
                (plan.fingerprint,),
            )

    def _stamp(self, conn: sqlite3.Connection, freshness_stamp: str | None, found: _Discovery) -> None:
        """Record the freshness key and what the build found of the store's collections, without touching the
        write generation."""
        log_entry = log_entry_at(self.vault_root, freshness_stamp)
        try:
            _record_state(conn, freshness_stamp, log_entry)
            _record_discovery(conn, found)
            conn.commit()
        except sqlite3.Error:
            log.debug("activation index freshness stamp could not be written", exc_info=True)

    def _collect(
        self,
        *,
        project_registry: Any = None,
        reuse: bool = False,
        observed: dict[str, Any] | None = None,
    ) -> tuple[
        list[_Candidate],
        dict[str, list[tuple[str, str, str]]],
        dict[str, list[str]],
        dict[str, int],
    ]:
        """Gather every anchor kind, cap to `MAX_ANCHORS`, THEN decide derived
        page aliases and measure term rarity — both over the full, capped
        catalogue, never pages alone (review round 3, MAJOR 6/7): a derived
        page name must not duplicate a collection's own title, and the count
        `rare_term` and the derived-name rarity gate measure against must
        cover exactly the anchors this index actually holds, of every kind.

        The effective activation-conventions registry is loaded ONCE here and
        threaded through the whole build — anchor membership, the skip list
        and the stopword/rarity threshold every derived-name decision in this
        build is measured against are the same registry read (`make-
        activation-conventions-vault-owned`).

        `observed`, when given, receives what the walk and the two registries read (`_BuildInputs`).
        """
        from . import activation_conventions, semantic_language_registry

        conventions = activation_conventions.load_conventions(self.vault_root).conventions
        semantic_registry = semantic_language_registry.load_registry(self.vault_root)
        raw_pages, outbound, names, project_members = _walk_page_entries(
            self.vault_root, conventions=conventions, reuse=reuse, observed=observed
        )
        records, plans = _collection_candidates(self.vault_root, carried=self._carried_candidates)
        if observed is not None:
            observed.update(semantic_registry=semantic_registry, collections=(records, plans))
        projects, project_edges = _project_candidates(
            self.vault_root, project_members, registry=project_registry
        )

        # Cap in the SAME order `anchors()` has always reported (pages first),
        # over anchor identities only — page entries are not `_Candidate`s yet.
        # Deduped with `dict.fromkeys` BEFORE the slice (review round 4,
        # MINOR): every anchor id here is built from a distinct page path,
        # collection path, `plan:<rel>#<plan id>` key or project key, so a
        # collision is not expected — but the slice below assumes it, and an
        # undeduped list would let a duplicate id consume two cap "positions"
        # while contributing only one distinct anchor, silently starving a
        # genuinely different anchor that had room under the cap.
        ordered_ids = list(
            dict.fromkeys(
                [entry["anchor_id"] for entry in raw_pages]
                + [c.anchor_id for c in records]
                + [c.anchor_id for c in plans]
                + [c.anchor_id for c in projects]
            )
        )
        kept_ids = frozenset(ordered_ids[:MAX_ANCHORS])
        raw_pages = [entry for entry in raw_pages if entry["anchor_id"] in kept_ids]
        other_candidates = [
            c for c in (*records, *plans, *projects) if c.anchor_id in kept_ids
        ]

        pages, term_owners = _finalize_anchor_aliases(
            raw_pages,
            other_candidates,
            stopwords=conventions.stopwords,
            rare_term_max_anchors=conventions.rare_term_max_anchors,
            semantic_registry=semantic_registry,
        )
        candidates = [*pages, *other_candidates]
        anchor_paths = {
            candidate.path: candidate.anchor_id
            for candidate in candidates
            if candidate.path
        }
        # Only the pages that an index names: to look for the others would read every page of the vault,
        # and a reply drops those by itself (`Silence.covers`).
        # The index keeps each closed page, so that a folder opens again without a build; readers leave them out.
        replaced = replace(source_corrections.silence(self.vault_root, with_closed_pages=True), unplaced=frozenset())
        edges = _resolve_links(outbound, names, anchor_paths, replaced)
        # A project anchor's member links, merged the same way a page's own
        # wikilink edges are: only for an anchor that survived the cap (the
        # same guard `_resolve_links` gets for free from `anchor_paths`
        # already being built from `kept_ids`).
        for anchor_id, rows in project_edges.items():
            if anchor_id not in kept_ids:
                continue
            edges.setdefault(anchor_id, []).extend(rows)
        candidates.sort(key=lambda candidate: candidate.anchor_id)
        term_counts = {term: len(ids) for term, ids in term_owners.items()}
        return candidates, edges, names, term_counts


@dataclass(frozen=True)
class _VectorPlan:
    """The signature vectors one index write leaves: anchor id -> (signature
    digest, float32 bytes), the encoder they belong to, and whether that
    differs from what is stored."""

    rows: dict[str, tuple[str, bytes]]
    fingerprint: str | None
    changed: bool
    #: The vectors stored when this plan was made.
    stored: dict[str, tuple[str, bytes]] = field(default_factory=dict)


def _runtime_managed() -> bool:
    """Whether a managed runtime owns this process (and schedules re-embeds)."""
    try:
        from . import readiness

        return bool(readiness.runtime_managed())
    except Exception:  # noqa: BLE001 - an unknown runtime is treated as unmanaged
        return False


def _signature_digest(signature: str) -> str:
    return hashlib.sha256(signature.encode("utf-8", "surrogatepass")).hexdigest()[:32]

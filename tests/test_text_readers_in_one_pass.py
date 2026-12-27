"""The former patterns define what the readers return."""

from __future__ import annotations

import itertools
import random
import re
import sys
import time
from types import SimpleNamespace

import pytest

from benchmarks.epistemic.projectors import exomem_vault
from evermatter import entity_recurrence as recurrence
from evermatter import indexes, provenance, source_closure, state_move, vault, working_set_index as working_set


_SPACES = tuple(chr(code) for code in range(sys.maxunicode + 1) if chr(code).isspace())
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://" + working_set._REFERENCE_CHAR + "*")
_PAREN = re.compile(r"^(?P<name>.+?)\s*\([^()]*\)\s*$")
_DASH = re.compile(r"^(?P<name>.+?)\s+[-–—]\s+\S.*$")
_SOURCE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
_ROW = re.compile(r"^- (?P<name>[^\[\n]*?) \((?P<count>\d+)\)(?P<rest>(?: —[^\n]*)?)[ \t]*\r?$")
_PAYLOAD = re.compile(r"^\s*exomem-origin:v1\s+(.+?)\s*$", re.DOTALL)
_TAG = re.compile(r"([A-Za-z][\w-]*)\s*:\s*([^\s]+)")
_CODE = re.compile(r"(`+)([^\n`]+?)\1")
_ENV = re.compile(r"(.*?)\s*\(ignore_errors=(yes|no)\)")
_BACKREF = re.compile(r"""(?m)^\s*-\s*["']?\[\[Zorvel\]\]["']?\s*\n?""")
_INLINE = re.compile(r"(?m)^(ingested_into:\s*)\[([^\n]*)\]\s*$")
_HEADING = re.compile(r"^(#{1,6})\s+(?P<title>.+?)\s*#*\s*$")


def _texts(alphabet, *parts, forms=("{}",)):
    for length in range(5):
        for letters in itertools.product(alphabet, repeat=length):
            for form in forms:
                yield form.format("".join(letters))
    rng = random.Random(147)
    tokens = (*alphabet, *_SPACES, *parts)
    for _ in range(40_000):
        text = "".join(rng.choices(tokens, k=rng.randrange(16)))
        yield rng.choice(forms).format(text)


def _match(match):
    return None if match is None else (match.groups(), match.regs)


def test_url_substitution():
    def replace(match):
        value = match[0]
        return " " + value[len(value.rstrip(working_set._CLOSERS)):]

    for text in _texts("a+:/ ", "0", "-", ".", "É", '"', "[", "]", "\\", "://", "://a.", "X+://"):
        before = list(_URL.finditer(text))
        after = [match for match in working_set._URL.finditer(text) if match["url"]]
        assert [(m[0], m.span()) for m in after] == [(m[0], m.span()) for m in before], repr(text)
        assert _URL.sub(replace, text) == working_set._URL.sub(
            lambda m: replace(m) if m["url"] else m[0], text
        ), repr(text)


def test_short_name_candidates(monkeypatch):
    leads = []

    def record(text):
        leads.append(text)
        return ("zorvel",)

    monkeypatch.setattr(working_set, "tokens_of", record)
    for text in _texts(
        "a ()-\n", "–", "—", "é", "(", ")", "_", ".", " (Zorvel)", " - ", " - - ",
        forms=("{}", "Zorvel{} (X)", "Zorvel{} — X", "Zorvel{} X"),
    ):
        stripped = text.strip()
        match = _PAREN.match(stripped) or _DASH.match(stripped)
        lead = match["name"].strip() if match else ""
        leads.clear()
        actual = working_set.derived_short_name(text, stopwords=frozenset())
        if not lead or "." in lead or lead.startswith("_"):
            assert actual is None and not leads, repr(text)
        else:
            assert actual == "zorvel" and leads == [lead], repr(text)


def _source_page(text):
    return SimpleNamespace(frontmatter={"sources": text})


def test_source_reference_targets(monkeypatch):
    targets = []
    identity_key = recurrence.identity_key

    def record(value):
        targets.append(value)
        return identity_key(value)

    monkeypatch.setattr(recurrence, "identity_key", record)
    for text in _texts("a[]#|", "[[", "]]", "é", ".md", "[[Zorvel#X|Y]]", "[[|[[Zorvel]]"):
        values = [value.strip().removesuffix(".md") for value in _SOURCE.findall(text) or [text]]
        targets.clear()
        assert recurrence._source_refs(_source_page(text)) == frozenset(map(identity_key, values)) - {""}, repr(text)
        assert targets == values, repr(text)


@pytest.fixture
def grammar(monkeypatch):
    monkeypatch.setattr(recurrence, "_cue_snapshot", lambda _: {
        "zorvel": (("zorvel", "zorvel"),),
        "zorvel long": (("zorvel", "zorvel"),),
        "a zorvel": (("zorvel", "zorvel"),),
    })
    entry = SimpleNamespace(identities=("zorvel", "zorvel long"), path="Zorvel.md")
    entity_types = SimpleNamespace()
    registry = SimpleNamespace(entries=(entry,))
    return recurrence.frame_grammar(entity_types, registry)


@pytest.mark.parametrize("kind", ["field", "copula", "object_frame"])
def test_frame_groups_and_positions(grammar, kind):
    if kind == "field":
        pattern = re.compile(
            rf"(?P<label>{recurrence._alternation(recurrence._BODY_FIELDS)})\s*:\s*(?P<values>.+?)\s*[.;!?]?"
        )
        actual = grammar.cues.field
        prefix = next(iter(recurrence._BODY_FIELDS)) + ":"
        forms = (prefix + "{}", prefix + "{}X", "{}")
        parts = (",", ";", "!", "?", "é", "ẞ", "?", "?:", " X ", prefix)
    elif kind == "copula":
        pattern = re.compile(
            r"(?P<candidate>.+?)\s+(?P<copula>is|was|are|were)\s+"
            r"(?:(?:a|an|the)\s+)?(?P<cue>zorvel\ long|a\ zorvel|zorvel)"
        )
        actual = grammar.cues.copula
        forms = ("{} is zorvel", "Zorvel{} was a zorvel long", "{}")
        parts = (" is ", " was ", " are ", " were ", " an ", " the ", " a ", "zorvel", "ẞ")
    else:
        pattern = re.compile(
            rf"(?P<candidate>.+?)\s+(?P<predicate>{recurrence._alternation(recurrence._RELATIONS)})\s+"
            r"(?P<object>zorvel\ long|zorvel)"
        )
        actual = grammar.object_frame
        predicate = next(iter(recurrence._RELATIONS))
        forms = ("{} " + predicate + " zorvel", "Zorvel{} " + predicate + " zorvel long", "{}")
        parts = (f" {predicate} ", "zorvel", "zorvel long", "é", "ẞ")
    for text in _texts("a :;!", *parts, forms=forms):
        for line in text.splitlines():
            view = recurrence._casefold_view(line)
            before, after = pattern.fullmatch(view.folded), actual.fullmatch(view.folded)
            assert _match(after) == _match(before), repr(view.folded)
            if before is not None:
                for name in pattern.groupindex:
                    assert view.group(after, name) == view.group(before, name)


def test_index_count_rows():
    for text in _texts(
        "a ()1\n", "[", "]", "—", " —", " (12)", " (٠)", " (2) — Zorvel",
        forms=("- {}", "- Zorvel (1){}", "- Zorvel{} (1)", "{}"),
    ):
        assert _match(indexes._PLAIN_FOLDER_BULLET.fullmatch(text)) == _match(_ROW.fullmatch(text)), repr(text)


def test_origin_payloads():
    for text in _texts(
        ' a{}"\n', ":", "[]", "1", "é", "exomem-origin:v1",
        forms=("exomem-origin:v1{}", " \nexomem-origin:v1 {}", "{}"),
    ):
        assert _match(provenance._ORIGIN_PAYLOAD_RE.fullmatch(text)) == _match(_PAYLOAD.fullmatch(text)), repr(text)


def test_provenance_tags():
    for text in _texts("a1:- ", "_", "Zorvel", "é", "値", "x:y", "00-abc:", "k:v:k"):
        before = [_match(m) for m in _TAG.finditer(text)]
        after = [_match(m) for m in provenance._TAG_RE.finditer(text) if m[2] is not None]
        assert after == before, repr(text)


def test_code_spans_mask_the_same_positions():
    for text in _texts("a`\n ", "``", "````", "~~~", "[[Zorvel]]", "\\`"):
        # Keep fence openers out of this comparison of the inline pass.
        body = "Z " + text.replace("\n", "\nZ ")
        assert vault._mask_code_spans(body) == _CODE.sub(lambda m: " " * len(m[0]), body), repr(body)


def test_environment_file_entries(monkeypatch):
    monkeypatch.setattr(state_move, "_environment_file_matches", lambda path, ignore: [(path, ignore)])
    for text in _texts(
        "a -(\n", ")", "=", "é", r"\x20", " (ignore_errors=yes)", "(ignore_errors=no)",
        forms=("{}", "{} (ignore_errors=yes)", "Zorvel (ignore_errors=no){}"),
    ):
        expected = [
            (state_move._env_file_path(raw, unit_text=False), flag == "yes" or raw.strip().startswith("-"))
            for raw, flag in _ENV.findall(text) or [(text, "no")]
            if raw.strip()
        ]
        assert state_move._env_file_entries({"EnvironmentFiles": [text]}, "") == expected, repr(text)


def test_backref_removal():
    for text in _texts(
        "a -'\n", '"', "[", "]", ",", "[[Zorvel]]", "ingested_into:", '\n- "[[Zorvel]]"',
        forms=("{}", "{}\n - [[Zorvel]] ", "ingested_into: [{}, [[Zorvel]]]", "- {}[[Zorvel]]"),
    ):
        expected = _BACKREF.sub("", text)
        if match := _INLINE.search(expected):
            entries = [item.strip() for item in match[2].split(",") if item.strip()]
            retained = [item for item in entries if item.strip("\"'") != "[[Zorvel]]"]
            expected = expected[:match.start()] + match[1] + "[" + ", ".join(retained) + "]" + expected[match.end():]
        assert source_closure._remove_backref(text, "[[Zorvel]]") == expected, repr(text)


def test_projector_heading_sections():
    for text in _texts("# a\n", "######", "### ", "ẞ", " Zorvel ", " #", "~~~", "```", forms=("{}", "##{}", "## {}")):
        expected = {}
        current, in_fence = "", False
        for line in text.splitlines():
            if line.lstrip().startswith(("```", "~~~")):
                in_fence = not in_fence
            elif not in_fence:
                if match := _HEADING.match(line):
                    current = match["title"].strip().casefold()
                    expected.setdefault(current, [])
                else:
                    expected.setdefault(current, []).append(line)
        assert exomem_vault._sections(text) == expected, repr(text)


@pytest.mark.timeout(5, method="signal", func_only=True)
@pytest.mark.parametrize(
    "reader",
    ["url", "paren", "dash", "source", "field", "copula", "object", "row", "payload", "tags", "code", "env", "backref", "projector"],
)
def test_reading_time_grows_with_text(reader, grammar):
    relation = next(iter(recurrence._RELATIONS))
    field = next(iter(recurrence._BODY_FIELDS))

    def row(n):
        text = "- " + " (1) — X" * n + "\nZorvel"
        indexes._refresh_notes_subindex_text(text, counts_by_type={}, counts_by_subfolder={})
        # The refresh splits at LF. Also check a rejected multiline value
        # at the pattern boundary, where the old reader retries descriptions.
        indexes._PLAIN_FOLDER_BULLET.fullmatch(text)

    readers = {
        "url": lambda n: working_set.subject_text("z" * n + " :// " + "z" * n),
        "paren": lambda n: working_set.derived_short_name("Zorvel" + " " * n + "(X"),
        "dash": lambda n: working_set.derived_short_name("Zorvel" + " " * n + "X"),
        "source": lambda n: recurrence._source_refs(_source_page("[[" * n + "]")),
        "field": lambda n: recurrence._scan_body(field + ": Zorvel" + " " * n + "X", grammar.cues, path="Zorvel.md"),
        "copula": lambda n: recurrence._scan_body("Zorvel" + " " * n + "is X", grammar.cues, path="Zorvel.md"),
        "object": lambda n: recurrence.anchor_frames(["Zorvel" + " " * n + relation + " X"], grammar, path="Zorvel.md"),
        "row": row,
        "payload": lambda n: provenance.parse_origin("<!-- exomem-origin:v1 X" + " " * n + "Y -->", managed=True),
        "tags": lambda n: provenance._scan_body("Zorvel.md", "<!-- " + "z" * n + " -->", None, None),
        "code": lambda n: vault.find_body_wikilinks("Z " + "`" * n + "X` [[Zorvel]]"),
        "env": lambda n: state_move._env_file_entries({"EnvironmentFiles": ["Zorvel" + " " * n]}, ""),
        "backref": lambda n: source_closure._remove_backref(" \n" * n + "Zorvel", "[[Zorvel]]"),
        "projector": lambda n: exomem_vault._sections("## Zorvel" + " " * n + "X"),
    }
    read = readers[reader]

    def elapsed(size):
        started = time.process_time()
        read(size)
        return time.process_time() - started

    # Compare growth as well as bounding the whole test. Smaller quadratic
    # cases can finish in time on their own but grow much faster than the text.
    short = min(elapsed(500) for _ in range(3))
    long = min(elapsed(3_000) for _ in range(2))
    assert long < 14 * short + 0.003

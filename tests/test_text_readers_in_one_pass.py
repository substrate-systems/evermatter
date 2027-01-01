"""The former patterns define what the readers return."""

from __future__ import annotations

import itertools
import random
import re
import sys
import signal
import time
from types import SimpleNamespace

import pytest

from benchmarks.epistemic.projectors import exomem_vault
from evermatter import entity_recurrence as recurrence
from evermatter import provenance, source_closure, state_move, vault, working_set_index as working_set


_SPACES = tuple(chr(code) for code in range(sys.maxunicode + 1) if chr(code).isspace())
_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://" + working_set._REFERENCE_CHAR + "*")
_REFERENCE = re.compile(working_set._STARTS_A_REFERENCE + working_set._REFERENCE_START + working_set._REFERENCE_CHAR + "*")
_SEGMENT = r"""[^\s"'`<>()\[\]{},\\/\u2018\u2019\u201c\u201d]+"""
_SLASH_RUN = re.compile(working_set._STARTS_A_REFERENCE + r"(?:" + _SEGMENT + r"[\\/])+" + working_set._REFERENCE_CHAR + "*")
_FOLDER = "Zorvel Fen"
_VAULT_PATH = re.compile(
    working_set._STARTS_A_REFERENCE
    + r"(?:" + working_set._DOT_RELATIVE + r"|" + working_set._PATH_ROOT + r"(?:" + _SEGMENT + r"[\\/])*)?"
    + re.escape(_FOLDER)
    + r"""[\\/][^\n"'`<>()\[\]{}\u2018\u2019\u201c\u201d]*?[^.\s\\/]\.[A-Za-z0-9]{1,8}"""
    + r"(?=[" + re.escape(working_set._CLOSERS) + r"]*(?:\s|$))"
)
_PAREN = re.compile(r"^(?P<name>.+?)\s*\([^()]*\)\s*$")
_DASH = re.compile(r"^(?P<name>.+?)\s+[-–—]\s+\S.*$")
_SOURCE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]")
_PAYLOAD = re.compile(r"^\s*exomem-origin:v1\s+(.+?)\s*$", re.DOTALL)
_ORIGIN_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.DOTALL)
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


def _old_vault_path(text):
    return _VAULT_PATH.sub(lambda match: working_set._final_segment(match[0]), text)


def _old_subject_text(text):
    def reference(match, relative=False, slash_run=False):
        whole = match[0]
        core = whole.rstrip(working_set._CLOSERS)
        if slash_run and not working_set._names_a_file(core):
            return whole
        kept = working_set._final_segment(core) if relative or slash_run else ""
        return (kept if slash_run else kept or " ") + whole[len(core):]

    text = _URL.sub(reference, text)
    parts, cursor = [], 0
    for start, end in working_set._quoted_spans(text):
        span = text[start:end]
        content = span[1:-1].strip()
        match = working_set._QUOTED_REFERENCE.match(content)
        if match:
            kept = working_set._final_segment(content) if match["relative"] else ""
            span = f" {kept} "
        elif working_set._SEPARATORS.search(content) and working_set._names_a_file(content):
            span = f" {working_set._final_segment(content)} "
        parts.extend((text[cursor:start], span))
        cursor = end
    parts.append(text[cursor:])
    text = _old_vault_path("".join(parts))
    text = _REFERENCE.sub(lambda match: reference(match, relative=bool(match["relative"])), text)
    return _SLASH_RUN.sub(lambda match: reference(match, slash_run=True), text)


@pytest.mark.parametrize("drawn", [False, True], ids=["exhaustive", "drawn"])
def test_subject_references_and_vault_paths(monkeypatch, drawn):
    monkeypatch.setattr(working_set, "managed_root_parts", lambda: (_FOLDER,))
    atoms = ("_", "/", f"{_FOLDER}/", "r.md sz://z z.io/r n@é:r ../r x/r.md x/r `x/r.md` ")
    parts = (
        *atoms, *_SPACES, *"a_*=.+-:/\\$%{}@,!?[]", *working_set._OPENERS, *working_set._CLOSERS,
        "www.z/", "z.z:٠/", "$z/", "${z}/", "%z%/", "~/", "z:" + "\\", "./", "..\\",
        "é", "漢", "\udc00", "@z.z:", "@z", "z.com/", "z/x", "z.md", "].md", ".md!",
        "r.abcdefgh", "r.abcdefghi", f"/_/{_FOLDER}/", f"{_FOLDER}/ ",
    )
    if drawn:
        seed = 193_479
        print(f"Subject and vault path comparison seed {seed}")
        rng = random.Random(seed)
        texts = ("".join(rng.choices(parts, k=rng.randrange(16))) for _ in range(300_000))
    else:
        texts = ("".join(tokens) for size in range(9) for tokens in itertools.product(atoms, repeat=size))
    cases = (
        f"{_FOLDER}/].md", f"{_FOLDER}/a.md! {_FOLDER}/b.md", f"../{_FOLDER}/ a.md",
        f"/z/{_FOLDER}/ a.md", f"${{z}}/{_FOLDER}/ a.md", f"{_FOLDER}/ a\u2028b.md",
        "x&_a@z:r _z.io/r __./r.md __z:/r _a@z.z: _a@z.z",
    )
    for text in itertools.chain(cases, texts):
        assert working_set._vault_path(_FOLDER, text) == _old_vault_path(text), repr(text)
        assert working_set.subject_text(text) == _old_subject_text(text), repr(text)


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


def test_origin_payloads():
    for text in _texts(
        ' a{}"\n', ":", "[]", "1", "é", "exomem-origin:v1",
        forms=("exomem-origin:v1{}", " \nexomem-origin:v1 {}", "{}"),
    ):
        assert _match(provenance._ORIGIN_PAYLOAD_RE.fullmatch(text)) == _match(_PAYLOAD.fullmatch(text)), repr(text)


def test_origin_comment_spans():
    from evermatter.markdown_regions import MarkdownPositionError, code_spans, outside

    for text in _texts(
        ("<!-- exomem-origin ", "-->", "<!--", "`", "\\", "\r\n"),
        "<!-- EXOMEM-ORIGIN", "<!-- exomem-originx", "<!-- exomem-origin:v1 ",
        "{", "}", "~~~~\n", "    ", "é",
    ):
        if "<!--" not in text or provenance.ORIGIN_MARK not in text.lower():
            assert provenance.parse_origin(text, managed=True).status == "absent", repr(text)
            continue
        try:
            code = code_spans(text)
        except MarkdownPositionError as error:
            with pytest.raises(MarkdownPositionError) as caught:
                provenance.parse_origin(text, managed=True)
            assert str(caught.value) == str(error), repr(text)
            continue
        spans = provenance._merged(
            _ORIGIN_COMMENT.match(text, opener.start()).span()
            for opener in provenance._ORIGIN_OPENER_RE.finditer(text)
            if outside(text, opener.start(), code)
        )
        assert provenance.parse_origin(text, managed=True).spans == spans, repr(text)


def test_provenance_tags():
    for text in _texts("a1:- ", "_", "Zorvel", "é", "値", "x:y", "00-abc:", "k:v:k"):
        before = [_match(m) for m in _TAG.finditer(text)]
        after = [_match(m) for m in provenance._TAG_RE.finditer(text) if m[2] is not None]
        assert after == before, repr(text)


def test_provenance_comment_lines():
    from evermatter.markdown_regions import MarkdownPositionError, scan_markdown

    for text in _texts(
        ("<!-- a:x -->", "<!-- a:y -->", "<!--", "-->", "\n", "`"),
        "<!-- A:X bare -->", "<!-- exomem-origin -->", "\r", "\r\n", "\\", "~~~\n", "é",
    ):
        body = provenance.without_carriers(text)
        if "<!--" not in body:
            assert provenance._scan_body("Zorvel.md", text, None, None) == [], repr(text)
            continue
        try:
            comments = scan_markdown(body).comment_spans
        except MarkdownPositionError as error:
            with pytest.raises(MarkdownPositionError) as caught:
                provenance._scan_body("Zorvel.md", text, None, None)
            assert str(caught.value) == str(error), repr(text)
            continue
        tags = {}
        for start, end in comments:
            comment = body[start:end]
            if "\n" not in comment and "\r" not in comment and comment.endswith("-->"):
                line = body.count("\n", 0, start) + 1
                tags.setdefault(line, {}).update(_TAG.findall(comment[4:-3]))
        expected = [
            provenance.ProvenanceFinding("Zorvel.md", line, row, tags[line])
            for line, row in enumerate(body.split("\n"), start=1) if tags.get(line)
        ]
        assert provenance._scan_body("Zorvel.md", text, None, None) == expected, repr(text)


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


@pytest.mark.timeout(5, method="signal" if hasattr(signal, "SIGALRM") else "thread", func_only=True)
@pytest.mark.parametrize(
    "reader",
    [
        "url", "scp", "stars", "equals", "vault path", "vault root", "paren", "dash", "source",
        "field", "copula", "object", "payload", "origin_comments", "tags", "comment_lines", "code", "env",
        "backref", "projector",
    ],
)
def test_reading_time_grows_with_text(reader, grammar, monkeypatch):
    monkeypatch.setattr(working_set, "managed_root_parts", lambda: (_FOLDER,))
    relation = next(iter(recurrence._RELATIONS))
    field = next(iter(recurrence._BODY_FIELDS))

    readers = {
        "url": lambda n: working_set.subject_text("z" * n + " :// " + "z" * n),
        "scp": lambda n: working_set.subject_text("+" + "_a" * n + "/Zorvel"),
        "stars": lambda n: working_set.subject_text("Zorvel " + "*" * n + " Fen"),
        "equals": lambda n: working_set.subject_text("x=" + "=*_" * n + "."),
        "vault path": lambda n: working_set.subject_text(f"{_FOLDER}/ " * n + "Zorvel"),
        "vault root": lambda n: working_set.subject_text("_/" * n + f" {_FOLDER}/"),
        "paren": lambda n: working_set.derived_short_name("Zorvel" + " " * n + "(X"),
        "dash": lambda n: working_set.derived_short_name("Zorvel" + " " * n + "X"),
        "source": lambda n: recurrence._source_refs(_source_page("[[" * n + "]")),
        "field": lambda n: recurrence._scan_body(field + ": Zorvel" + " " * n + "X", grammar.cues, path="Zorvel.md"),
        "copula": lambda n: recurrence._scan_body("Zorvel" + " " * n + "is X", grammar.cues, path="Zorvel.md"),
        "object": lambda n: recurrence.anchor_frames(["Zorvel" + " " * n + relation + " X"], grammar, path="Zorvel.md"),
        "payload": lambda n: provenance.parse_origin("<!-- exomem-origin:v1 X" + " " * n + "Y -->", managed=True),
        "origin_comments": lambda n: provenance.parse_origin("<!-- exomem-origin " * n, managed=True),
        "tags": lambda n: provenance._scan_body("Zorvel.md", "<!-- " + "z" * n + " -->", None, None),
        "comment_lines": lambda n: provenance._scan_body("Zorvel.md", "z" * (256 * n) + "\n" + "<!-- a:b -->\n" * n, None, None),
        "code": lambda n: vault.find_body_wikilinks("Z " + "`" * n + "X` [[Zorvel]]"),
        "env": lambda n: state_move._env_file_entries({"EnvironmentFiles": ["Zorvel" + " " * n]}, ""),
        "backref": lambda n: source_closure._remove_backref(" \n" * n + "Zorvel", "[[Zorvel]]"),
        "projector": lambda n: exomem_vault._sections("## Zorvel" + " " * n + "X"),
    }
    read = readers[reader]

    def elapsed(size):
        count, started = 0, time.process_time()
        while (spent := time.process_time() - started) < 0.05:  # Windows ticks in 16 ms.
            read(size)
            count += 1
        return spent / count

    # Compare growth as well as bounding the whole test. Smaller quadratic
    # cases can finish in time on their own but grow much faster than the text.
    short = min(elapsed(500) for _ in range(3))
    long = min(elapsed(3_000) for _ in range(2))
    assert long < 14 * short

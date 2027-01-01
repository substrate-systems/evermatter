"""The address and wikilink scans report what the patterns do, in time that grows with the page."""

from __future__ import annotations

import ast
import itertools
import random
import re
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from linkify_it import LinkifyIt

from evermatter import (
    activation,
    artifact_role_state,
    audit,
    audit_fix,
    entity_recurrence,
    epistemic_graph,
    overview,
    semantic_contract,
    semantic_writes,
    vault,
    working_set_index,
)
from evermatter.address_spans import address_spans, addresses
from evermatter.governance import bridges, egress

_ADDRESS_CASES = (
    "See http://a.example/path, then https://b.example.com/q?x=1&y=2#top.",
    "(http://c.example/wiki/Name_(disambiguation)) [d](http://d.example) <http://e.example>",
    '"http://f.example/quoted" \'g.example.com\' `http://h.example` {ftp://i.example:21/x}',
    "http://пример.рф/путь и хост.рф, naïve.example.com, 漢字 http://j.example/漢字。",
    "line one http://k.example/end\r\nwww.l.example.org\r\n\r\n//m.example.net/x\r\n",
    "mail n@example.com, o.p+q@mail.example.co.uk; mailto:r@example.com (s@example.com)",
    '{"a":"t@example.com","b":"u.example.com","c":"http://v.example.com/1"}',
    "a@b@example.com @w.example.com x@ 192.168.1.1 v1.2.3 localhost:8080",
    "http:// //// ://y.example.com ///z.example.com HTTP://UPPER.EXAMPLE.COM",
    "https://a.example/a.b, https://a.example/[c](d) http://a.example/x)y] e.example.com.",
    "[[Note.example.com|alias]] [f](g.example.com) <a href=\"http://h.example\">h.example.com</a>",
    # linkify-it reads a host before `<` only when something domain-like follows somewhere.
    "a example.com<br>\nplain words\n",
    "a example.com<br>\nplain words www.\n",
    "a example.com<br> http://b.example.org then www.\n",
    "a example.com\uff5c b.example.com:80 end",
    # A refused `//` holds its characters: the `http:` behind it is never offered, a later one is.
    "a@example.com//http://x",
    "a@example.com///mailto:b@example.com",
    "http://a.example/x\udc00.example.com \udc00b@example.com",
)
_ADDRESS_PARTS = (
    "http://", "https://", "//", "mailto:", "example", ".com", ".org", "www.", "localhost", "a", "é", "п", ".рф",
    " ", " ", "\n", "\r\n", "\u00a0", ".", ",", ":", ";", "/", "-", "_", "@", '"', "'", "(", ")", "[", "]",
    "<", ">", "|", "\uff5c", "=", "$", "1", ".1.", ":80", "http://b.example/p", "c@example.com", "d.example.io",
)
_WIKILINK_CASES = (
    "[[A]] [[A|b]] [[A#c|d]] ![[e.png]]",
    "[[[A]]] [[a[b]] [[a|[[b]] [[|[[a]] [[]][[b]] [[a|]] [[a||b]]",
    "[[unclosed\n[[B]]\r\n[[c\r\nd]] ]] [[",
    "[[a]b]] [[a|b]c]] [[x[[y|z]]w]] `[[code]]`",
    "see [[Übung|a | b]] and [[a|\n]] [[a|[[b]",
)
_WIKILINK_PATTERNS = (
    vault._WIKILINK_PATTERN,
    working_set_index._WIKILINK,
    activation._WIKILINK_RE,
    epistemic_graph._FRONTMATTER_WIKILINK,
    semantic_contract._WIKILINK_RE,
    audit.WIKILINK_PATTERN,
    audit_fix._YAML_WIKILINK,
    semantic_writes.MOVE_WIKILINK_PATTERN,
    # These three let a target run over a line end.
    overview._WIKILINK,
    artifact_role_state._WIKILINK,
    bridges._WIKILINK_RE,
)
_MARKDOWN_LINK_PATTERNS = (entity_recurrence._MARKDOWN_LINK, bridges._MARKDOWN_LINK_RE, overview._MD_LINK)


def test_address_spans_are_linkify_its_own() -> None:
    linkify = LinkifyIt()
    rng = random.Random(7)
    composed = ("".join(rng.choice(_ADDRESS_PARTS) for _ in range(rng.randrange(1, 30))) for _ in range(1500))
    found = 0
    for text in (*_ADDRESS_CASES, *composed):
        expected = [(match.index, match.last_index, match.url) for match in linkify.match(text) or ()]
        assert list(addresses(text)) == expected, repr(text)
        found += len(expected)
    assert found > 500  # the composed texts do hold addresses


def test_address_spans_walk_adjacent_scheme_names_as_linkify_it_does() -> None:
    linkify = LinkifyIt()
    atoms = ("http:", "mailto:", "//", "/", " ", "a@example.com", "x")
    for length in range(1, 6):
        for parts in itertools.product(atoms, repeat=length):
            text = "".join(parts)
            expected = [(match.index, match.last_index, match.url) for match in linkify.match(text) or ()]
            assert list(addresses(text)) == expected, repr(text)


def test_wikilink_iteration_is_finditer() -> None:
    every_short_string = (
        "".join(chars) for length in range(7) for chars in itertools.product("[]|\na", repeat=length)
    )
    for text in itertools.chain(_WIKILINK_CASES, every_short_string):
        for pattern in _WIKILINK_PATTERNS:
            expected = [(match.span(), match.groups()) for match in pattern.finditer(text)]
            found = [(match.span(), match.groups()) for match in vault.iter_wikilinks(pattern, text)]
            assert found == expected, (pattern.pattern, text)


def test_markdown_link_iteration_is_finditer() -> None:
    for text in ("".join(chars) for length in range(8) for chars in itertools.product("[]()\na", repeat=length)):
        for pattern in _MARKDOWN_LINK_PATTERNS:
            expected = [(match.span(), match.groups()) for match in pattern.finditer(text)]
            found = [(match.span(), match.groups()) for match in vault.iter_markdown_links(pattern, text)]
            assert found == expected, (pattern.pattern, text)


#: A title after a link destination: the definition that `egress._without_link_title` meets in one pass.
_LINK_TITLE = re.compile(r"""\s+(?:"[^"]*"|'[^']*'|\([^()]*\))?\s*$""")


def test_a_destination_without_its_title_is_what_the_pattern_leaves() -> None:
    every_short_string = ("".join(chars) for length in range(7) for chars in itertools.product(" \"'()a", repeat=length))
    rng = random.Random(11)
    composed = ("".join(rng.choice(" \t\r\n\x0b\x1c\x85\xa0\u2003\u3000\"'()a/.") for _ in range(rng.randrange(20)))
                for _ in range(60_000))
    cut = 0
    for text in itertools.chain(every_short_string, composed):
        expected = _LINK_TITLE.sub("", text)
        assert egress._without_link_title(text) == expected, repr(text)
        cut += expected != text.rstrip()
    assert cut > 500  # the texts do hold titles


@pytest.mark.parametrize("inside", ["page" + " " * 3000 + "x", "page" + " " * 3000 + '"x'])
def test_a_long_link_target_is_judged_in_linear_time(tmp_path: Path, inside: str) -> None:
    (tmp_path / "Knowledge Base" / "Notes").mkdir(parents=True)
    gate = egress._ArtifactReferenceGate(tmp_path, principal=None, purpose=None)
    started = time.process_time()
    gate._unanswered_destinations(f"See [the page]({inside}) for more.")
    assert time.process_time() - started < 2


class _CutLinks:
    """The gate's search for cut links, over a vault with a few visible names."""

    _cut_links = egress._ArtifactReferenceGate._cut_links
    _is_visible_path = egress._ArtifactReferenceGate._is_visible_path
    _unanswered_names = egress._ArtifactReferenceGate._unanswered_names
    _operation_text = False

    def _answered(self, page: str, _wikilink: bool) -> bool:
        return page in ("Ax", "a/Ax", "b")

    def _visible_path(self, path: str) -> bool:
        return path in ("a/[[b", "a/Ax", "[[b/c")

    def _longest_path(self) -> int:
        return 12


def _opened_and_not_closed(gate: _CutLinks, text: str) -> set[tuple[int, int]]:
    """The links that `text` opens and does not close, each read by itself: the definition."""
    found = set()
    for match in egress._OPENED_LINK.finditer(text):
        page, (start, end) = match[1], match.span()
        line = text[end:].split("\n", 1)[0]
        passage = re.split(r"[\n`]", text[:start])[-1] + re.split(r"[\n`]", text[start:])[0]
        if not page.strip() or page.startswith("`") or gate._is_visible_path(passage.strip()):
            continue
        if line[:1] in ("|", "#") and line and gate._answered(page.strip(), True):
            continue
        if line[:1] == "]" and line[1:].strip() and not line[1:].startswith(egress._ELLIPSIS):
            continue
        if line[:1] == "[" and not page[-1].isspace() and not line.startswith("[["):
            continue
        if page[0].isspace() and vault._mask_code_spans(text)[start] != "[":
            continue
        rest = "" if line[:1] == "[" else line
        found.add((start, start + len((match[0] + rest).rstrip())))
    return found


def _hidden_at_one_end(text: str) -> set[tuple[int, int]]:
    """The links whose brackets the start of `text` or an ellipsis hides, read sign by sign: the definition."""
    found: set[tuple[int, int]] = set()
    at, opened, cut, half, depth = 0, 0, 0, None, 0
    while at < len(text):
        dots = next((mark for mark in egress._ELLIPSIS if text.startswith(mark, at)), None)
        if dots is not None:
            end = at + len(dots)
            if half is not None and text[half + 1:at].strip() and text[end:end + 1] != "]":
                found.add((half, at))
            opened, cut, half, depth, at = end if opened is None else opened, end, None, 0, end
            continue
        double = text[at + 1:at + 2] == text[at]
        if text[at] == "\n":
            opened, cut, half, depth = None, None, None, 0
        elif text[at] == "[":
            if cut is not None and not text[cut:at].strip() and not double:
                half = at
            else:
                depth += 1
        elif text[at] == "]":
            if half is not None and not depth and not double:
                half = None
            elif depth:
                depth -= 1
            elif opened is not None and double:
                lead = text[opened:at]
                if lead.strip():
                    found.add((at - len(lead.lstrip()), at + 2))
                opened, cut, half = None, None, None
        at += 1
    if half is not None and text[half + 1:].strip():
        found.add((half, len(text)))
    return found


def test_cut_links_are_marked_as_if_each_were_read_by_itself() -> None:
    gate, rng, several, hidden = _CutLinks(), random.Random(13), 0, 0
    merged = egress._ArtifactReferenceGate._merged
    parts = ("[[", "[[", "[[", "[", "]", "\n", "`", "...", "|", "#", " ", "\r", "a", "Ax", "a/", "b", "/c", "x.md", "!", "\u2028")
    for _ in range(60_000):
        text = "".join(rng.choice(parts) for _ in range(rng.randrange(14)))
        opened, ends = _opened_and_not_closed(gate, text), _hidden_at_one_end(text)
        assert merged(text, list(gate._cut_links(text, []))) == merged(text, [*opened, *ends]), repr(text)
        several += len(opened) > 1
        hidden += bool(ends)
    assert several > 1_000 and hidden > 1_000


@pytest.mark.parametrize("opened", ["[[a ", "[[a] ", "`[[a", "[[ ", "[a"])
def test_many_cut_links_in_one_line_are_found_in_linear_time(opened: str) -> None:
    text = "a/" + opened * (1_000_000 // len(opened)) + "z"
    started = time.process_time()
    list(_CutLinks()._cut_links(text, []))
    assert time.process_time() - started < 4


def test_hidden_file_names_are_found_as_if_each_were_searched_by_itself() -> None:
    rng, found = random.Random(17), 0
    parts = ("a", "b", ".", ".md", "a.md", "a.md.md", "b c.md", "a a", "(a", "é.md", "-", "%20", "/", " ", "(", "\n", "[[", "_")
    for _ in range(20_000):
        text = "".join(rng.choice(parts) for _ in range(rng.randrange(12)))
        names = {"".join(rng.choice(parts[:14]) for _ in range(rng.randrange(1, 4))) for _ in range(4)}
        expected = sorted(match.span() for name in names
                          for match in re.finditer(rf"(?<![\w./%-]){re.escape(name)}(?![\w/%-])", text))
        assert sorted(egress._name_spans(text, names)) == expected, (text, names)
        found += len(expected)
    assert found > 1_000


@pytest.mark.parametrize("name", ["n{}.md", "n {}.md"])
def test_many_hidden_file_names_are_found_in_linear_time(name: str) -> None:
    names = [name.format(number) for number in range(40_000)]
    text = " ".join(f"[[a/{name}" for name in names) + "\n" + " ".join(names)
    started = time.process_time()
    assert sum(1 for _ in egress._name_spans(text, set(names))) == len(names)
    links = [(match.start(), match.end()) for match in re.finditer(r"\[\[a/n ?\d+\.md", text)]
    assert sum(1 for _ in _CutLinks()._unanswered_names(text, links, [])) == len(names) == len(links)
    assert time.process_time() - started < 8


def test_replacing_found_links_is_sub() -> None:
    pattern = entity_recurrence._MARKDOWN_LINK
    for text in ("", "plain", "[a](b)", "x [a](b)[c](d) [e](f", "[[a]](b) ](c) [d](e)\n"):
        links = vault.iter_markdown_links(pattern, text)
        assert vault.replace_matches(text, links, lambda link: link.group(1)) == pattern.sub(r"\1", text)


#: Scans that keep the pattern's own search, each with the reason that no page body can reach it.
_BOUNDED_SCANS = {
    # One `sources` entry of the frontmatter, read block by block: each ends at its closing brackets, and the second
    # alternative takes a target that failed as a whole. The first refuses a target for an empty heading, which the
    # linear walk would skip past.
    ("entity_recurrence.py", r"\[\[([^\]|#]++)(?:#[^\]|]++)?(?:\|[^\]]++)?\]\]|\[\[[^\]|#]++(?:#[^\]|]*+)?"),
    # One wrapped line of the terminal pane.
    ("ask.py", r"\[\[[^\]]+\]\]"),
}
_SCANS = frozenset({"finditer", "findall", "sub", "subn", "split", "search"})


def _reads_over_openers(pattern: str) -> bool:
    """Whether a link pattern reads on from each opener over the next ones, so openers cost their square."""
    compiled = re.compile(pattern)
    return any(
        (match := compiled.search("a" + text)) is not None and match.span() == (1, 1 + len(text))
        for text in ("[[a[[b]]", "[a[b](c)", "[a[b]", "[a](b[a](c)")
    )


def _literal_pattern(call: ast.AST) -> str | None:
    """The literal pattern a `re` call takes, if it reads over openers."""
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.args):
        return None
    module, source = call.func.value, call.args[0]
    if not (isinstance(module, ast.Name) and module.id == "re" and isinstance(source, ast.Constant)):
        return None
    return source.value if isinstance(source.value, str) and _reads_over_openers(source.value) else None


def _bound_patterns(tree: ast.AST) -> dict[str, str]:
    return {
        target.id: pattern
        for node in ast.walk(tree) if isinstance(node, ast.Assign) and (pattern := _literal_pattern(node.value))
        for target in node.targets if isinstance(target, ast.Name)
    }


def _opener_scans(sources: dict[str, str]) -> set[tuple[str, str]]:
    """Each `(file, pattern)` that a scanning method applies to a pattern which reads over openers."""
    trees = {name: ast.parse(text) for name, text in sources.items() if r"\[" in text}
    bound = {name: _bound_patterns(tree) for name, tree in trees.items()}
    anywhere = {constant: pattern for patterns in bound.values() for constant, pattern in patterns.items()}
    names = re.compile(r"\b(?:" + "|".join(map(re.escape, anywhere)) + r")\b")
    found = set()
    for name, text in sources.items():
        if name not in trees and not (anywhere and names.search(text)):
            continue
        for node in ast.walk(trees.get(name) or ast.parse(text)):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _SCANS):
                continue
            pattern, owner = _literal_pattern(node) or _literal_pattern(node.func.value), node.func.value
            if isinstance(owner, ast.Name):
                pattern = pattern or bound.get(name, {}).get(owner.id) or anywhere.get(owner.id)
            elif isinstance(owner, ast.Attribute):
                pattern = pattern or anywhere.get(owner.attr)
            if pattern:
                found.add((Path(name).name, pattern))
    return found


def test_no_body_scan_tries_every_opener() -> None:
    """A link pattern whose target may hold another opener is walked with `vault.iter_wikilinks` or
    `vault.iter_markdown_links`. One C call over a page of openers would hold the interpreter, and a
    health probe with it, for the square of the page's length."""
    root = Path(vault.__file__).parent
    sources = {str(path.relative_to(root)): path.read_text(encoding="utf-8") for path in root.rglob("*.py")}
    assert _opener_scans(sources) == _BOUNDED_SCANS


def test_the_opener_guard_sees_each_way_to_scan() -> None:
    pattern = r"\[\[([^\]]+)\]\]"
    define = f'import re\nLINK = re.compile(r"{pattern}")\n'
    for scan in ("LINK.finditer(body)", f're.sub(r"{pattern}", "", body)', f're.compile(r"{pattern}").findall(body)'):
        assert _opener_scans({"a.py": define + scan}) == {("a.py", pattern)}, scan
    assert _opener_scans({"a.py": define, "b.py": "import a\na.LINK.search(body)"}) == {("b.py", pattern)}
    assert _opener_scans({"a.py": define + "iter_wikilinks(LINK, body)\nLINK.match(body)"}) == set()
    assert _opener_scans({"a.py": 'import re\nre.findall(r"\\[\\[([^\\[\\]]+)\\]\\]", body)'}) == set()


def _cost(scan: Callable[[str], object], text: str) -> float:
    """The least CPU time of one scan, measured over batches long enough to time."""

    def batch() -> float:
        count, started = 0, time.process_time()
        while True:
            scan(text)
            count += 1
            if (spent := time.process_time() - started) >= 0.1:  # Windows ticks in 16 ms.
                return spent / count

    return min(batch() for _ in range(3))


def _repeated(unit: str, size: int, end: str = "") -> str:
    parts, length = [], 0
    while length < size:
        parts.append(unit.replace("%d", str(len(parts))))
        length += len(parts[-1])
    return "".join(parts) + end


def _addresses(text: str) -> int:
    return sum(1 for _ in address_spans(text))


@pytest.mark.parametrize(
    ("scan", "unit", "end"),
    [
        (_addresses, "see http://a.example/%d now\n", ""),
        (_addresses, "http://a.example/%d ", ""),
        (_addresses, "[a](http://a.example/%d)", ""),
        (_addresses, "a%d.example.com ", ""),
        (_addresses, "a%d@example.com ", ""),
        (_addresses, '"a%d",', " b@example.com"),
        (_addresses, "a%d@example.com // ", ""),
        (vault.find_body_wikilinks, "[", ""),
        (vault.find_body_wikilinks, "[[a ", ""),
        (vault.find_body_wikilinks, "[[a|[[ ", ""),
        (vault.find_body_wikilinks, "[[|", "a]]"),
        (entity_recurrence._markdown_text, "[", ""),
        (entity_recurrence._markdown_text, "[[a ", ""),
        (entity_recurrence._markdown_text, "[a](b ", ""),
    ],
)
def test_scan_cost_grows_with_the_page_not_its_square(
    scan: Callable[[str], object], unit: str, end: str,
) -> None:
    small = _cost(scan, _repeated(unit, 4_000, end))
    large = _cost(scan, _repeated(unit, 16_000, end))
    # Four times the text: a linear scan costs about 4 times as much, a quadratic one about 16.
    assert large < 8 * small, f"{small:.6f}s at 4 KB, {large:.6f}s at 16 KB"


def test_a_long_line_of_links_takes_its_context_once() -> None:
    line = "[[a]] " * 200
    found = vault._scan_wikilinks(line + "\n")
    assert len(found) == 200 and {context for _lineno, context, _target in found} == {line.strip()[:240]}
    # The same string, not 200 copies: a copy for each link costs the square of the line.
    assert len({id(context) for _lineno, context, _target in found}) == 1


def test_a_header_of_open_brackets_is_scanned_quickly() -> None:
    header = "---\nabout: '[[It''s here]]'\nnote: " + "[[a " * 1_000 + "\n---\n"
    small = "---\nabout: '[[It''s here]]'\nnote: plain\n---\n"
    assert [target for _lineno, _context, target in vault._scan_wikilinks(small)] == ["It's here"]
    # The Python scanner reads each open bracket's stack again and takes about twenty times as long.
    slow = _cost(lambda text: list(yaml.scan(text, Loader=yaml.SafeLoader)), header[4:-5])
    assert _cost(vault._scan_wikilinks, header) < slow / 3


def _review_vault(root: Path, body: str) -> Path:
    pages = root / "Knowledge Base" / "Notes" / "Insights"
    pages.mkdir(parents=True)
    dated = "---\ntype: insight\nstatus: active\nupdated: 2020-01-01\n---\n"
    (pages / "linked.md").write_text(f"{dated}# Linked\n\nBody.\n", encoding="utf-8")
    (pages / "linking.md").write_text(f"{dated}# Linking\n\n{body}\n", encoding="utf-8")
    return root


def test_the_review_audit_reads_a_page_of_open_brackets_in_linear_time(tmp_path: Path) -> None:
    """The review pass audits every page body once a started server is quiet."""

    def cost(size: int) -> float:
        root = _review_vault(tmp_path / str(size), _repeated("[[", size))
        return _cost(lambda _text: audit.audit(root, categories=["stale_review"]), "")

    base, small, large = cost(0), cost(8_000), cost(32_000)
    # The rest of an audit does not depend on the page. A square scan of the larger page dwarfs it.
    assert large - base < 8 * max(small - base, base), f"{base:.4f}s empty, {small:.4f}s, {large:.4f}s"


def test_the_review_audit_counts_links_as_the_pattern_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    link = "Knowledge Base/Notes/Insights/linked"
    body = f"[[ [[{link}|a [[{link}]] text [[{link}#part]] `[[{link}]]` [[|{link}]]\n[[unclosed\n[[{link}]]"
    root = _review_vault(tmp_path, body)

    def findings() -> list[dict]:
        report = audit.audit(root, categories=["stale_review"])
        return sorted((finding.__dict__ for finding in report.findings), key=repr)

    found = findings()
    monkeypatch.setattr(vault, "iter_wikilinks", lambda pattern, text: pattern.finditer(text))
    assert found and found == findings()


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("no code [[A]]\n", "no code [[A]]\n"),
        ("слово `[[A]]` [[B]]\n", "слово         [[B]]\n"),
        ("a\n```py\n[[A]]\r\n```\n[[B]]\n", "a\n     \n      \n   \n[[B]]\n"),
        ("~~~\n[[A]]\n```\n[[B]]", "   \n     \n   \n     "),
        ("``a`b`` `x\ny` [[C]]", "`   b`   x\ny` [[C]]"),
    ],
    ids=["no-code", "inline", "fence", "open-fence", "uneven-backticks"],
)
def test_code_becomes_spaces_at_the_same_offsets(text: str, masked: str) -> None:
    assert vault._mask_code_spans(text) == masked

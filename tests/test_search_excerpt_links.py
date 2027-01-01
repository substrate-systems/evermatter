"""A search preview never starts or ends inside half a link, and tells a restricted caller nothing new.

`fixtures/preview_links.json` says of each text which links it holds. The Rust reader reads it too.
"""

import json
import random
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_connector_boundary import configured_boundary  # noqa: F401
from test_dataset_value_search import _as_external, _note, _preserve
from test_derived_identifier_egress import _call_bound
from test_vault_store_embeddings import install_encoder

from evermatter import capabilities, embeddings, find, page_names, preview_links, readiness, vault
from evermatter import find_results as excerpts
from evermatter.find_types import Hit
from evermatter.governance import egress, projection_runtime
from evermatter.governance.principal import (
    RequestPrincipal,
    library_scope,
    owner_principal,
    request_scope,
)

CASES = json.loads((Path(__file__).parent / "fixtures" / "preview_links.json").read_text(encoding="utf-8"))
RADIUS, LIMIT, COMPACT = excerpts.EXCERPT_RADIUS, excerpts.EXCERPT_MAX_LEN, egress.COMPACT_HIT_EXCERPT_MAX
MATCH = "stoneware"


def page(body, title="Workshop"):
    return SimpleNamespace(
        body=body, search_body=body, body_stripped=body.strip(), body_norm=body.strip().lower(),
        title=title, title_norm=title.lower(),
    )


def plain(body, start, end):
    """The cut of a preview that knows no links."""
    shown = body[start:end]
    if start > 0:
        shown = "…" + shown.lstrip()
    if end < len(body):
        shown = shown.rstrip() + "…"
    return excerpts.collapse(shown)


def spans(case):
    """Each link of a case as its start, its label's start and end, and its end."""
    found, after = [], 0
    for whole, label in case["links"]:
        at = case["text"].index(whole, after)
        inner = at + whole.index(label, 1) if label else at + len(whole)
        if label and whole.startswith(("[[", "![[")):
            inner = at + whole.index("|") + 1
        found.append((at, inner, inner + len(label), at + len(whole)))
        after = at + 1
    return found


def without_half_links(text, links, at, side):
    """What a cut at `at` leaves of the text on its left or right `side`, written out letter by letter."""
    across = [link for link in links if link[0] < at < link[3]]
    here = range(at) if side == "left" else range(at, len(text))
    gone = {i for start, label, label_end, end in across for i in here if start <= i < label or label_end <= i < end}
    _, label, label_end, _ = max(across)
    if label < at < label_end and not text[at - 1].isspace() and not text[at].isspace():
        first, last = at, at
        while first > label and not text[first - 1].isspace():
            first -= 1
        while last < label_end and not text[last].isspace():
            last += 1
        rest = text[label:first] if side == "left" else text[last:label_end]
        if rest.strip() and not set(text[first:last]) & set("[]()"):
            gone |= set(range(first, last))
    letters = "".join("\0" if i in gone else text[i] for i in here)
    return "…".join(piece for piece in letters.split("\0") if piece and not piece.isspace())


@pytest.mark.parametrize("case", CASES, ids=[case["text"][:30] for case in CASES])
def test_a_cut_leaves_out_half_of_a_link_that_closes_and_of_nothing_else(case):
    text, links = case["text"], spans(case)
    for at in range(1, len(text)):
        keep = MATCH + " " + "x" * (RADIUS - 3 - at) + "\n\n"
        shown = excerpts.make_excerpt(page(keep + text), MATCH, whole_links=True)
        if any(start < at < end for start, _, _, end in links):
            rest = without_half_links(text, links, at, "left")
            gap = "…" if text[:at].startswith(("[", "!")) else ""
            assert shown == excerpts.collapse(keep + gap + rest).rstrip("…") + "…", at
        else:
            assert shown == plain(keep + text, 0, len(keep) + at), at

        keep = "\n\n" + "y" * (RADIUS - 3 - len(text) + at) + " " + MATCH + " after"
        shown = excerpts.make_excerpt(page(text + keep), MATCH, whole_links=True)
        if any(start < at < end for start, _, _, end in links):
            rest = without_half_links(text, links, at, "right")
            assert shown == "…" + excerpts.collapse(rest + keep).lstrip("…"), at
        else:
            assert shown == plain(text + keep, at, len(text + keep)), at


@pytest.mark.parametrize("case", [case for case in CASES if "rendered" in case])
def test_title_rendering_leaves_code_as_written(case, tmp_path):
    from evermatter.page_names import _without_cut_link

    (tmp_path / "nelvori.md").write_text("# Velnora\n", encoding="utf-8")
    resolver = vault.WikilinkResolver(tmp_path)
    shown = vault.render_title_links(_without_cut_link(case["text"]), tmp_path, resolver=resolver)
    assert shown.text == case["rendered"]


def test_the_wikilinks_are_those_that_the_vault_reads():
    """One definition of a wikilink: the preview changes exactly where `iter_body_wikilinks` has one."""
    pieces = ["[[", "]]", "[", "]", "|", "`", "``", "```", "~~~", "\n", "\n\n", " ", "!", "glaze", "slip", "[[slip|glaze]]"]
    chance = random.Random(4524)
    changed = 0
    for _ in range(3000):
        text = "".join(chance.choice(pieces) for _ in range(chance.randint(4, 24))).strip() or "glaze"
        body = f"{MATCH} {'x' * chance.randint(40, 95)}\n\n{text} end"
        cut = len(MATCH) + RADIUS
        if cut >= len(body):
            continue
        links = [
            match.start() - (body[match.start() - 1] == "!") for match in vault.iter_body_wikilinks(body)
            if match.start() - (body[match.start() - 1] == "!") < cut < match.end()
        ]
        shown = excerpts.make_excerpt(page(body), MATCH, whole_links=True)
        assert (shown != plain(body, 0, cut)) == bool(links), (body, cut)
        changed += bool(links)
    assert changed > 100


#: Each way to make a preview, with the place of its cut and what it writes after it.
LANES = {
    "literal": (len(MATCH) + RADIUS, "…", lambda body: excerpts.make_excerpt(page(body), MATCH, whole_links=True)),
    "stem": (len(MATCH) + RADIUS, "…", lambda body: excerpts.stem_anchored_excerpt(
        page(body), "stonewares", whole_links=True)),
    "start": (LIMIT, "", lambda body: excerpts.make_excerpt(page(body), "", whole_links=True)),
    "chunk": (LIMIT, "…", lambda body: excerpts.semantic_excerpt(page(body), MATCH, body, None, whole_links=True)),
    "rows": (LIMIT, "", lambda body: excerpts.collapsed_excerpt(body, MATCH, whole_links=True)),
    "compact": (COMPACT, " …", lambda body: egress.project(
        Hit(path="Notes/guide.md", type="insight", scope=None, title="Workshop", updated="2026-01-01", excerpt=body),
        egress.LEVEL_FULL, compact=True, query_norm=MATCH)["excerpt"]),
}


def cut_in(lane, link, token):
    """A page whose preview in `lane` ends right after `token` of `link`."""
    room = LANES[lane][0] - len(MATCH) - 2 - link.index(token) - len(token)
    before = f"{MATCH} {'x' * room} "
    return before, before + link + " and later words" * 9


@pytest.mark.parametrize("lane", LANES)
def test_every_lane_keeps_the_label_and_drops_the_address(lane):
    mark = LANES[lane][1] or "…"
    for token, kept in (("Workshop Hand", "glaze table"), ("table](No", "glaze table"), ("glaze ta", "glaze")):
        before, body = cut_in(lane, "[glaze table](Notes/Workshop Handbook.md)", token)
        if lane == "compact" and token.startswith("table"):
            kept = "glaze"  # This cut goes back to the last space, here the one in the label.
        assert LANES[lane][2](body) == f"{before}…{kept}{mark}", token


@pytest.mark.parametrize("lane", LANES)
@pytest.mark.parametrize("text", [
    "[[Glaze table and more", "[glaze table](Notes/Glaze table and more", "`[glaze table](Notes/Glaze.md)`",
    "`visible: Callable[[str], bool]`", "[glaze\n\ntable](Notes/Glaze table.md)",
    "https://example.com/glaze-table/and-more-rooms", "<mailto:workshop@example.com>",
])
def test_every_lane_keeps_the_cut_in_text_that_is_no_link(lane, text):
    cut, mark, show = LANES[lane]
    for token in (text[:3], text[: len(text) // 2], text[:-1]):
        if lane == "compact" and "\n" in text:
            continue  # A finished excerpt holds no line breaks.
        body = cut_in(lane, text, token)[1]
        cut_text = " ".join(body.split())[:cut] if lane in ("compact", "rows") else body[:cut]
        if lane == "compact":
            cut_text = cut_text.rsplit(" ", 1)[0]
        assert show(body) == excerpts.collapse(cut_text) + mark, token


@pytest.mark.parametrize(("link", "token", "expected"), [
    ("[[Notes/Workshop|stoneware bowl]]", "bowl", "…stoneware bowl"),
    ("[stoneware bowl](Notes/Workshop.md)", "Workshop", "…stoneware bowl"),
    ("![stoneware bowl](Images/Cover.png)", "Cover", "…stoneware bowl"),
    ("[![stoneware bowl](Images/Cover.png)](Notes/Gallery.md)", "Cover", "…stoneware bowl"),
    ("[![stoneware bowl](Images/Cover.png)](Notes/Gallery.md)", "Gallery", "…![stoneware bowl](Images/Cover.png)"),
    ("[workshop](Notes/stoneware.md)", "stoneware", "…workshop…stoneware"),
    ("[the workshop table](Notes/Handbook.md)", "Hand", "…the workshop table"),
    ("[the workshop table](Notes/Handbook.md)", "the work", "…the"),
    ("[workshop](Notes/Handbook.md)", "work", "…work"),
    ("[https://example.com/room](https://example.com/room)", "[https://example.com/ro", "…https://example.com/ro"),
])
def test_the_label_and_the_matching_words_stay(link, token, expected):
    prefix = "x" * (LIMIT - link.index(token) - len(token) - 1) + " "
    body = prefix + link + " after"
    shown = excerpts.semantic_excerpt(page(body), MATCH, body, None, whole_links=True)
    assert shown == prefix + expected + "…"


@pytest.mark.parametrize(("body", "query"), [
    ("炻器的烧成记录。请访问https://example.com/kiln了解更多信息。" + "釉料需要在一千二百度以上烧制，" * 20 + "然后慢慢冷却。", "炻器"),
    ("2026-01-01,GET,https://a.example/api/orders,200,stoneware-order,warehouse-7," + "kiln-shelf-4," * 20 + "done",
     "stoneware"),
    ("| stoneware | https://a.example/orders|" + "|".join(["kiln-shelf-4"] * 20) + "| done |", "stoneware"),
])
def test_a_cut_in_a_bare_address_is_todays_cut(body, query):
    """An address runs to the next white space. In text without spaces the words after it would go with it."""
    source = page(body)
    hit = Hit(path="Notes/guide.md", type="insight", scope=None, title="Workshop", updated="2026-01-01", excerpt=body)
    assert excerpts.make_excerpt(source, query, whole_links=True) == excerpts.make_excerpt(source, query)
    assert excerpts.stem_anchored_excerpt(source, query, whole_links=True) == excerpts.stem_anchored_excerpt(source, query)
    assert excerpts.make_excerpt(source, "", whole_links=True) == excerpts.make_excerpt(source, "")
    assert excerpts.semantic_excerpt(source, query, body, None, whole_links=True) == excerpts.semantic_excerpt(
        source, query, body, None)
    assert excerpts.collapsed_excerpt(body, query, whole_links=True) == excerpts.collapsed_excerpt(body, query)
    compact = egress.project(hit, egress.LEVEL_FULL, compact=True, query_norm=query)["excerpt"]
    assert compact == egress.project(hit, egress.LEVEL_FULL, compact=True)["excerpt"]


def test_a_preview_of_nothing_but_a_link_stays_as_it_is():
    link = "[[Notes/" + "Workshop handbook " * 40 + "]]"
    assert excerpts.make_excerpt(page(link), "", whole_links=True) == link[:LIMIT].rstrip()


def test_random_cuts_show_only_whole_pieces_of_the_page():
    """Each piece between two ellipses stands in the page, and no piece holds half of a link's address."""
    chance = random.Random(4524)
    changed = 0
    for _ in range(1500):
        texts = [chance.choice(CASES)["text"] for _ in range(chance.randint(2, 9))]
        texts.insert(chance.randint(0, len(texts)), MATCH)
        body = chance.choice((" ", "\n", "\n\n")).join(texts)
        shown = excerpts.make_excerpt(page(body), MATCH, whole_links=True)
        at = body.index(MATCH)
        before = plain(body, max(0, at - RADIUS), min(len(body), at + len(MATCH) + RADIUS))
        whole = excerpts.collapse(body)
        assert MATCH in shown and all(piece.strip() in whole for piece in shown.split("…")), body
        letters = iter(before)
        assert all(letter == "…" or letter in letters for letter in shown), body
        changed += shown != before
    assert changed > 300


@pytest.mark.parametrize("lane", ["literal", "stem", "start", "chunk", "rows", "compact"])
def test_a_preview_keeps_todays_cut_unless_its_caller_asks(lane):
    """A caller that forgets to say who reads gets the cut that the release gate knows."""
    body = cut_in(lane, "[[Notes/Workshop Handbook|the glaze table]]", "Workshop Hand")[1]
    hit = Hit(path="Notes/guide.md", type="insight", scope=None, title="Workshop", updated="2026-01-01", excerpt=body)
    shown = {
        "literal": lambda: excerpts.make_excerpt(page(body), MATCH),
        "stem": lambda: excerpts.stem_anchored_excerpt(page(body), "stonewares"),
        "start": lambda: excerpts.make_excerpt(page(body), ""),
        "chunk": lambda: excerpts.semantic_excerpt(page(body), MATCH, body, None),
        "rows": lambda: excerpts.collapsed_excerpt(body, MATCH),
        "compact": lambda: egress.project(hit, egress.LEVEL_FULL, compact=True)["excerpt"],
    }[lane]()
    cut, mark, _ = LANES[lane]
    assert shown == (body[:cut].rsplit(" ", 1)[0] if lane == "compact" else body[:cut]) + mark


def test_only_an_unrestricted_owner_gets_previews_without_half_links(vault):
    guest = RequestPrincipal(audience_id="external", surface="mcp")
    assert not excerpts.whole_links_for_caller(vault), "no surface said who reads"
    for scope, expected in ((library_scope(), True), (request_scope(owner_principal(surface="mcp")), True),
                            (request_scope(guest), False)):
        with scope:
            assert excerpts.whole_links_for_caller(vault) is expected


@pytest.mark.parametrize("body", [
    "see [[Notes/pevran ledger " + "of the kiln " * 30 + "|the ledger]]",
    "old [[ note then pevran is due on friday " + "and later " * 40,
    "write `[[pevran tide log` " + "and later " * 40,
], ids=["a match in the cut target", "a link that never closes", "a link in code"])
def test_a_chat_reply_keeps_the_match_that_the_preview_kept(body, vault, monkeypatch):
    """The reply that shows links by title dropped everything behind an open `[[`, the matching word included."""
    monkeypatch.setattr(capabilities, "shows_links_by_title", lambda: True)
    monkeypatch.setattr(find, "borrow_query_resolver", lambda root, *_args, **_kwargs: find._get_query_resolver(root))
    _note(vault, "Notes/guide.md", body, updated="2026-01-01", number=1)
    written = next(vault.rglob("guide.md")).relative_to(vault).as_posix()
    hit = Hit(path=written, type="insight", scope=None, title="Guide", updated="2026-01-01", excerpt=body)
    shown = {}
    for who in ("owner", "guest"):
        principal = owner_principal(surface="mcp") if who == "owner" else RequestPrincipal(audience_id="external", surface="mcp")
        with request_scope(principal):
            asked_for = "zovrel pevran" if excerpts.whole_links_for_caller(vault) else None
            released = egress.project(hit, egress.LEVEL_FULL, compact=True, query_norm=asked_for)
            reply = page_names.name_released_reply(vault, {"hits": [released]})
        assert "path" not in reply["hits"][0], "the reply names the page by its id"
        shown[who] = reply["hits"][0]["excerpt"]
    assert "pevran" in shown["owner"]
    assert "pevran" not in shown["guest"], "a restricted caller's reply is as before"


def test_a_chat_reply_from_a_projection_still_loses_half_a_link(vault, monkeypatch):
    """No preview is trimmed there, so a half link in one was not kept for its words."""
    monkeypatch.setattr(find, "borrow_query_resolver", lambda root, *_args, **_kwargs: find._get_query_resolver(root))
    with request_scope(owner_principal(surface="mcp")):
        assert page_names._title_link_renderer(vault)("see [[Notes/Workshop Hand") == "see [[Notes/Workshop Hand"
        monkeypatch.setattr(projection_runtime, "has_preactivated_projection_runtime", lambda root: True)
        assert page_names._title_link_renderer(vault)("see [[Notes/Workshop Hand") == "see…"


def test_a_connector_that_limits_the_owner_keeps_todays_cut(configured_boundary, vault):  # noqa: F811
    config, authenticate = configured_boundary
    for client, expected in (("limited", False), ("full", True)):
        who = authenticate(client)
        with request_scope(who):
            assert excerpts.whole_links_for_caller(vault) is expected, client
    config.write_text("{", encoding="utf-8")
    with request_scope(who):
        assert not excerpts.whole_links_for_caller(vault), "a boundary that cannot be read"


def test_a_cut_far_from_every_link_reads_none(monkeypatch):
    reads = []
    monkeypatch.setattr(preview_links, "_bracketed", lambda *given: reads.append(given) or [], raising=False)
    words = "The workshop fires the clay overnight. " * 80
    for body in (f"{MATCH} {words}[[Glaze]]", f"[[Glaze]] {words}{MATCH} {words}", f"{MATCH} [[Glaze {words}"):
        at = body.index(MATCH)
        shown = excerpts.make_excerpt(page(body), MATCH, whole_links=True)
        assert shown == plain(body, max(0, at - RADIUS), min(len(body), at + len(MATCH) + RADIUS))
    assert reads == []


def test_a_very_long_link_costs_only_the_part_in_reach(monkeypatch):
    reads = []
    original = preview_links._bracketed

    def counted(text, cut):
        reads.append(len(text))
        return original(text, cut)

    monkeypatch.setattr(preview_links, "_bracketed", counted)
    for link in ("[[" + "x" * (400 * 1024) + "]]", "[[" * (200 * 1024), "[a](" * (100 * 1024) + ")"):
        body = f"{MATCH} {link}"
        shown = excerpts.make_excerpt(page(body), MATCH, whole_links=True)
        assert shown == plain(body, 0, len(MATCH) + RADIUS)
    assert all(size <= 2 * preview_links.REACH for size in reads)


@pytest.mark.parametrize("words", [8, 600])
def test_a_chunk_that_starts_inside_a_link_is_read_in_its_page(words):
    """The index cuts a long paragraph at any word and folds its white space, whatever the length of the chunk."""
    title = "Part 2 of 3: Workshop handbook"
    rest = "Stoneware is fired in the workshop after drying." + " It cools overnight." * (words // 3)
    source = f"opening [[Reference page|working   notes]] {rest}"
    chunk = f"{title}\n\nnotes]] {rest}"
    for owner, given in ((page(source, title), {}), (page("handbook", "Handbook"), {"chunk_page": page(source, title)})):
        shown = excerpts.semantic_excerpt(owner, MATCH, chunk, None, whole_links=True, **given)
        assert "]]" not in shown and "notes… Stoneware is fired in the workshop after drying." in shown


NAME, ALIAS = "cobalt-heron-ledger", "zebrafish payroll merger plan"
SECRET = f"[[{NAME}|{ALIAS}]]"
#: Any four letters in a row of the hidden name or of its alias tell it.
PIECES = {word[at:at + 4] for word in (NAME, *ALIAS.split()) for at in range(len(word) - 3)}
#: Only a match this long leaves an excerpt for the compact cut. It falls after the second word of the alias.
PHRASE = " ".join([MATCH] * 16)
OPENED = f"[[{NAME}|ox fee"
PHRASED = f"{PHRASE} {'v' * (COMPACT - len(PHRASE) - len(OPENED) - 4)} {OPENED} cut pay]] and later"


def told(shown):
    return sorted(piece for piece in PIECES if any(piece in text for text in shown))


def asked(vault, reader, **given):
    """The previews of this test's pages in one whole search with its release gate."""
    for _ in range(80):
        found = _call_bound(vault, reader, "find", graph=False, limit=50, **given)
        if isinstance(found, dict) and found.get("__error__") == "RetrievalIndexWarming":
            time.sleep(0.25)
            continue
        hits = found["hits"] if isinstance(found, dict) else found
        named = {Path(hit["path"]).name: hit["excerpt"] for hit in hits}
        return {name: shown for name, shown in named.items() if name.startswith(("kiln", "start"))}
    raise AssertionError("the index never became ready")


def test_a_restricted_reader_sees_no_piece_of_a_hidden_link(vault, monkeypatch):
    """The whole search: the hidden link cut at random places in its name and alias, at either end and at both.

    What the reader sees is the same, letter for letter, when no preview may leave half a link out.
    """
    install_encoder(monkeypatch)
    _note(vault, f"Notes/Withheld/{NAME}.md", "# Hidden\n\nWithheld words.", updated="2026-11-01", number=1)
    chance = random.Random(4524)
    for number in range(2, 14):
        kind = ("right", "left", "both")[number % 3]
        room = [RADIUS - 2 - chance.randint(1, len(SECRET) - 1) for _ in range(2)]
        left = f"{SECRET} {'y' * room[0]} " if kind != "right" else ""
        right = f" {'x' * room[1]} {SECRET}" if kind != "left" else ""
        _note(vault, f"Notes/Kiln/kiln-{number}.md", f"{left}{MATCH}{right} and later", updated="2026-11-01", number=number)
    # Two pages for the lanes that start at the first word of a page, of a chunk or of a dataset's row.
    for number, size in ((14, 30), (15, 52)):
        _note(vault, f"Notes/Kiln/start-{number}.md", f"{MATCH} {'z' * (LIMIT - len(MATCH) - size)} {SECRET} and later",
              updated="2026-11-02", number=number)
    _note(vault, "Notes/Kiln/start-16.md", PHRASED, updated="2026-11-02", number=16)
    _preserve(vault, "kiln-rows.json", json.dumps({"item": f"{MATCH} {'w' * (LIMIT - 50)} {SECRET} and later"}).encode())
    reader = _as_external(
        vault, selector='paths: ["**"]', ceiling=egress.LEVEL_FULL, hidden='paths: ["Notes/Withheld/**"]',
    )
    embeddings.index_incremental(vault)

    searches = [{"query": MATCH, "mode": mode, "detail": detail} for mode in ("keyword", "hybrid") for detail in ("full", "compact")]
    phrase = {"query": f'"{PHRASE}"', "mode": "keyword", "detail": "compact"}
    for given in (*searches, {"query": "stonewares", "mode": "hybrid"}, {"query": ""}, phrase):
        # The owner reads first, so that an answer kept for the owner would show.
        owner = asked(vault, None, **given)
        assert all(shown.count("[[") == shown.count("]]") for shown in owner.values()), (given, owner)
        seen = asked(vault, reader, **given)
        assert len(seen) >= (1 if given is phrase else 14) and all(seen.values()), (given, seen)
        assert told(seen.values()) == [] and not any("ox fee" in shown for shown in seen.values()), (given, seen)
        if given is phrase:
            assert "…ox fee …" in owner["start-16.md"], "the compact cut falls into the link"
            assert seen["start-16.md"].endswith("v [unavailable] …"), "the caller's cut keeps the whole mark"
        with monkeypatch.context() as patched:
            patched.setattr(excerpts, "whole_links_for_caller", lambda root: False)
            patched.setenv("EVERMATTER_FIND_CACHE_SIZE", "0")
            assert asked(vault, reader, **given) == seen, given
    readiness.reset()


@pytest.mark.parametrize(("body", "query", "title"), [
    ("zovrel " + "x" * 60 + " [label](https://a.example/pevran/" + "q" * 80 + ")", "zovrel pevran", ""),
    ("\u0345 [](https://a.example/" + "q" * 300 + ")", "zovrel", "Zovrel"),
    ("start [label](Notes/" + "İ" * 18 + "pevran/" + "q" * 300 + ")", "pevran", ""),
])
def test_a_trim_keeps_the_matches_and_readability_of_the_plain_window(body, query, title):
    source = page(body, title)
    plain = excerpts.make_excerpt(source, query)
    shown = excerpts.make_excerpt(source, query, whole_links=True)
    assert all(word not in plain.lower() or word in shown.lower() for word in query.split())
    assert any(char.isalnum() for char in shown)


@pytest.mark.parametrize("asked_for", ["what did i decide about the bicycle", "bicycle", "why is a bicycle slow"])
def test_a_letter_or_a_repeated_word_in_a_cut_path_does_not_keep_it(asked_for):
    """Letters were counted, so the "i" of a question kept half of nearly any stored path."""
    body = "bicycle racks by the write " + "x" * 50 + " [[Notes/History/bicycle-racks-" + "q" * 90 + "]]"
    shown = excerpts.stem_anchored_excerpt(page(body, ""), asked_for, whole_links=True)
    assert shown == "bicycle racks by the write " + "x" * 50 + "…"


@pytest.mark.parametrize(("path", "asked_for", "kept"), [
    ("Fahrradst\u00e4nder", "stoneware st\u00e4nder", True), ("\u559d\u8336\u8bb0\u5f55", "stoneware \u8336", True),
    ("History", "stoneware is", False),
], ids=["a compound", "a script without spaces", "letters of another word"])
def test_the_only_place_of_a_second_word_keeps_the_cut(path, asked_for, kept):
    body = "stoneware " + "x" * 60 + f" [[Notes/{path}/" + "q" * 90 + "]]"
    shown = excerpts.stem_anchored_excerpt(page(body, ""), asked_for, whole_links=True)
    assert (path in shown) is kept


def test_a_quoted_phrase_in_a_cut_path_stays():
    body = "racks by a bicycle " + "x" * 60 + " [[Notes/bicycle racks " + "q" * 90 + "]]"
    shown = excerpts.make_excerpt(page(body, ""), '"bicycle racks" by', whole_links=True)
    assert "[[Notes/bicycle racks" in shown


def test_rows_map_the_cut_across_a_long_gap():
    body = "zovrel" + " " * 5000 + " [pevran](a" + "q" * 300 + ")"
    assert excerpts.collapsed_excerpt(body, "zovrel", whole_links=True) == "zovrel …pevran…"


def test_rows_keep_a_space_at_the_plain_boundary():
    body = "x" * (LIMIT - 1) + " [a](b)"
    assert excerpts.collapsed_excerpt(body, "zovrel", whole_links=True) == "x" * (LIMIT - 1) + " "


def test_a_chunk_starts_in_its_link_even_when_the_first_gap_was_folded():
    rest = "end]] zovrel near the quay and beyond"
    source = page("opening [[pevran|working end]]   " + rest.split("]] ")[1])
    assert excerpts.semantic_excerpt(source, "zovrel", rest, None, whole_links=True) == "…end… zovrel near the quay and beyond"


def test_compact_reads_links_before_folding_lines():
    body = "zovrel " + "x" * (COMPACT - 24) + " [alven orvaz\n\n pevran](" + "q" * 300 + ")"
    assert excerpts.compact_excerpt(body, COMPACT, "zovrel") == excerpts.compact_excerpt(body, COMPACT, None)

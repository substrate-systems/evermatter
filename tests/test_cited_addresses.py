"""A committed note names the addresses that no Source holds (`unsaved_addresses`), read from the reply itself.

The served cases drive the in-process MCP server over a vault of files, so they read the field after the terminal
projection and egress; the store cases run a save as a service runs it. Names, pages and addresses are invented.
"""

from __future__ import annotations

import asyncio
import json
import random
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from lifecycle_fixtures import PLANNING_PATH, planning_manifest
from test_undeclared_referents import _isolated_settings as _isolated_settings
from test_vault_store_migration import coordinator_url as coordinator_url
from test_vault_store_migration import vault as vault  # noqa: F811 -- `stored` builds on it
from test_vault_store_served import call as store_call
from test_vault_store_served import store_thread, worker_writes
from test_vault_store_served import stored as stored
from test_vocabulary_registries import _served

from evermatter import (
    cited_addresses,
    due_state,
    duplicates,
    lexstore,
    markdown_regions,
    mutation_terminal,
    prominence,
    write_intake,
)
from evermatter.governance.principal import RequestPrincipal, library_scope, request_scope

SWITCH = "EVERMATTER_UNSAVED_ADDRESSES"
FIELD = "unsaved_addresses"
ALONE = "A standalone review with no counterpart."
ARTICLE = "https://journal.example.org/reefs/slow-growth"


@pytest.fixture(autouse=True)
def _switched_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(SWITCH, "on")
    cited_addresses.forget()
    yield
    cited_addresses.forget()


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The served vault with a current lexical catalogue, which the lookup of an address reads."""
    root, call = _served(tmp_path, monkeypatch)
    monkeypatch.delenv("EVERMATTER_LEXICAL_BACKEND", raising=False)
    assert lexstore.get_store(root).rebuild_atomic()
    return root, call


def _note(call, title: str, text: str, **extra) -> dict:
    made = call("create_note", {
        "title": title, "type": "insight", "unlinked_reason": ALONE,
        "content": f"## Observations\n\n- [finding] The reef grew.\n\n{text}\n", **extra,
    })
    assert "error" not in made, made
    return made


def _named(reply: dict) -> list[str]:
    return reply.get(FIELD, {}).get("addresses", [])


def _source(root: Path, call, url: str, title: str = "Slow growth of reefs") -> dict:
    saved = call("save_source", {
        "title": title, "url": url, "source_kind": "article", "content": f"The text of {title}.",
    })
    assert "error" not in saved, saved
    assert lexstore.source_url_candidates(root, duplicates.canonical_url(url)), saved
    return saved


# --- 2.1: what names an address --------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [f"See [the article]({ARTICLE}).", f"Read at {ARTICLE}."], ids=["link", "bare"])
def test_a_new_note_an_edit_and_an_observation_name_an_address_that_no_source_holds(served, text: str) -> None:
    _root, call = served
    made = _note(call, "Reef review", text)
    assert made[FIELD] == {"addresses": [ARTICLE], "guidance": cited_addresses.guidance("silent")}
    assert "save_source" in made[FIELD]["guidance"]

    edited = call("edit_note", {
        "note": "Reef review", "why": "Name the second article.", "action": "replace_text",
        "old_text": "The reef grew.", "new_text": f"The reef grew. {text.replace('slow-growth', 'edited')}",
        "unlinked_reason": ALONE,
    })
    assert "error" not in edited, edited
    assert _named(edited) == [ARTICLE.replace("slow-growth", "edited")]

    observed = call("add_observation", {
        "note": "Reef review", "category": "finding", "unlinked_reason": ALONE,
        "text": text.replace("slow-growth", "observed"),
    })
    assert "error" not in observed, observed
    assert _named(observed) == [ARTICLE.replace("slow-growth", "observed")]


def test_an_address_in_code_is_not_named(served) -> None:
    _root, call = served
    made = _note(call, "Code review", f"Run `curl {ARTICLE}`.\n\n```\nGET {ARTICLE}/raw\n```\n\n    {ARTICLE}/indented")
    assert FIELD not in made


def test_an_edit_inside_an_open_code_block_names_nothing(served) -> None:
    """The added line alone does not show that it lies in code: the page does."""
    _root, call = served
    _note(call, "Script page", "```\nGET /first\n```")
    edited = call("edit_note", {
        "note": "Script page", "why": "Name the call in full.", "action": "replace_text",
        "old_text": "GET /first", "new_text": f"GET {ARTICLE}", "unlinked_reason": ALONE,
    })
    assert "error" not in edited, edited
    assert FIELD not in edited


@pytest.mark.parametrize(("text", "found"), [
    ("[a](https://a.example/x_(y)) and <https://b.example/z>", ["https://a.example/x_(y)", "https://b.example/z"]),
    ("(https://a.example/caf\u00e9?q=\u00fc), then https://a.example/a_b_c.", ["https://a.example/caf\u00e9?q=\u00fc", "https://a.example/a_b_c"]),
    ("[a](https://a.example/caf\u00e9%20bar)", ["https://a.example/caf\u00e9%20bar"]),
    ("[by name][ref] is cited\n\n[ref]: https://a.example/defined", ["https://a.example/defined"]),
    ("[https://a.example/label](https://a.example/target)", ["https://a.example/target"]),
    ("a.example/x, mail@a.example, ftp://a.example/x and ![p](https://a.example/p.png)", []),
    ("| t |\n|---|\n| https://a.example/cell |", ["https://a.example/cell"]),
])
def test_web_addresses_reads_links_and_bare_addresses_as_written(text: str, found: list[str]) -> None:
    assert list(markdown_regions.web_addresses(text)) == found


def test_reading_only_the_paragraphs_with_an_address_gives_what_the_whole_page_gives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The short parse of a page is an equal of the whole parse, over pages that mix every block that can hide one."""
    pieces = [
        "Plain prose.", "See https://a.example/{n} there.", "[a](https://a.example/{n}) in `code` and *more*",
        "`https://a.example/{n}`", "`open\nhttps://a.example/{n} close`", "    https://a.example/{n}", "\thttps://a.example/{n}",
        "- item https://a.example/{n}", "  https://a.example/{n}", "- item", "1. one\n   https://a.example/{n}", "> quote https://a.example/{n}",
        "# Head https://a.example/{n}", "```\nhttps://a.example/{n}\n```", "~~~", "<div>\nhttps://a.example/{n}\n</div>", "<!-- https://a.example/{n}",
        "| a | b |\n|---|---|\n| https://a.example/{n} | x |", "[r]: https://a.example/{n}", "[text][r]", "https://a.example/{n}\n===", " \t",
        "\\https://a.example/{n}", "![p](https://a.example/{n})",
    ]
    pick = random.Random(20)
    pages = [
        "\n\n".join(pick.choice(pieces).format(n=n) for n in range(pick.randint(1, 7))) + "\n" for _ in range(3000)
    ]
    short = [markdown_regions.web_addresses(page) for page in pages]
    reduced = sum(markdown_regions._address_blocks(page) != page for page in pages)
    monkeypatch.setattr(markdown_regions, "_address_blocks", lambda text: text)
    assert short == [markdown_regions.web_addresses(page) for page in pages]
    assert reduced > 100 and any(short)


@pytest.mark.parametrize("old", [
    "[it](https://a.example/x_y?p=1&q=2)", "[it](https://a.example/x\\_y?p=1&q=2)", "[it](HTTPS://A.example:443/x_y?p=1&amp;q=2#part)",
])
def test_an_old_address_in_any_spelling_is_subtracted(old: str) -> None:
    new = "https://a.example/x_y?p=1&q=2"
    assert cited_addresses._added(f"See {new} and {new}3.", f"Old: {old} there.") == {f"{new}3": f"{new}3"}


# --- 2.2: what names nothing -----------------------------------------------------------------------------------------


def test_an_address_that_a_source_holds_in_another_spelling_is_not_named(served) -> None:
    root, call = served
    _source(root, call, ARTICLE)
    made = _note(call, "Reef review", ARTICLE.replace("https://journal", "HTTPS://Journal") + "#results")
    assert FIELD not in made


def test_a_source_whose_address_is_stored_as_written_is_found(served) -> None:
    root, call = served
    url = "https://journal.example.org/r\u00e9cifs?q=\u00eele"
    _source(root, call, url)
    assert FIELD not in _note(call, "Reef review", f"See [the article]({url}) and {url}.")


def test_an_address_that_the_page_had_before_is_not_named(served) -> None:
    _root, call = served
    _note(call, "Reef review", f"See {ARTICLE}.")
    cited_addresses.forget()
    edited = call("edit_note", {
        "note": "Reef review", "why": "Say why it matters.", "action": "replace_text",
        "old_text": f"See {ARTICLE}.", "new_text": f"The base is [the article]({ARTICLE}).", "unlinked_reason": ALONE,
    })
    assert "error" not in edited, edited
    assert FIELD not in edited


def test_a_successor_does_not_name_what_its_predecessor_cited(served) -> None:
    _root, call = served
    _note(call, "Reef review", f"See {ARTICLE}.")
    cited_addresses.forget()
    replaced = call("supersede_note", {
        "note": "Reef review", "why": "The finding changed.", "title": "Reef review, second",
        "content": f"## Observations\n\n- [finding] The reef shrank, see {ARTICLE} and {ARTICLE}/second.\n",
        "unlinked_reason": ALONE,
    })
    assert "error" not in replaced, replaced
    assert _named(replaced) == [f"{ARTICLE}/second"]


@pytest.mark.parametrize("url", [
    "https://journal.example.org", "https://journal.example.org/", "http://localhost:8000/x", "http://intranet/x",
    "http://127.0.0.1/x", "http://192.168.1.4/x", "http://[::1]/x", "http://[fe80::1]/x",
])
def test_a_site_and_a_local_host_are_not_named(served, url: str) -> None:
    _root, call = served
    assert FIELD not in _note(call, "Local review", f"See <{url}> and {url} there.")


def test_a_query_without_a_path_is_a_page(served) -> None:
    _root, call = served
    assert _named(_note(call, "Query review", "See https://journal.example.org/?id=7 there.")) == [
        "https://journal.example.org/?id=7"
    ]


def test_a_source_an_entity_page_a_recap_and_a_plan_item_get_no_line(served) -> None:
    root, call = served
    manifest = root / PLANNING_PATH
    (manifest.parent / "Items").mkdir(parents=True)
    manifest.write_text(planning_manifest(), encoding="utf-8")
    text = f"Kept for later: {ARTICLE}/data"
    replies = {
        "source": call("save_source", {"title": "Page of links", "source_kind": "article", "url": f"{ARTICLE}/links", "content": text}),
        "entity": call("connect_memory", {
            "operation": "create-entity", "entity_type": "organization", "name": "Reef Institute", "summary": text,
        }),
        "recap": call("episode_memory", {"action": "record", "subject": "Reef talk", "summary": text, "worked_on": [text]}),
        "plan item": call("plan_memory", {
            "action": "add", "collection": PLANNING_PATH, "why": "Keep the task.",
            "item": {
                "title": "Read the article", "kind": "outcome", "status": "planned", "commitment": "committed",
                "horizon": "quarter",
            }, "body": text,
        }),
    }
    assert not {kind: reply["error"] for kind, reply in replies.items() if "error" in reply}
    assert not [kind for kind, reply in replies.items() if FIELD in json.dumps(reply)]


@pytest.mark.parametrize("page_type", ["source", "evidence", "entity", "record", "plan", "collection", None])
def test_only_a_compiled_page_is_read(tmp_path: Path, page_type: str | None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every page that is no compiled note is left out by its role, before anything of it is parsed."""
    monkeypatch.setattr(markdown_regions, "web_addresses", lambda _text: pytest.fail("the page was parsed"))
    state = _state(f"See {ARTICLE}.", compiled=False, page_type=page_type)
    with library_scope():
        assert cited_addresses.block(tmp_path, state) is None


@pytest.mark.parametrize("disposition", ["off", "advisory", "silent"])
def test_the_line_follows_proactive_capture(served, monkeypatch: pytest.MonkeyPatch, disposition: str) -> None:
    from evermatter import envelope

    _root, call = served
    active = envelope.active
    monkeypatch.setattr(envelope, "active", lambda *a, **k: {**active(*a, **k), "proactive_capture": disposition})
    made = _note(call, "Reef review", f"See {ARTICLE}.")
    if disposition == "off":
        assert FIELD not in made
    else:
        assert made[FIELD]["guidance"] == cited_addresses.guidance(disposition)
        assert ("offer to keep it" in made[FIELD]["guidance"]) == (disposition == "advisory")


# --- 2.3: bounds and memory ------------------------------------------------------------------------------------------


def test_a_reply_names_three_addresses_and_says_nothing_about_the_rest(served) -> None:
    _root, call = served
    links = [f"https://site{number}.example.org/page" for number in range(20)]
    made = _note(call, "Page of links", "\n".join(f"- {link}" for link in links))
    assert _named(made) == links[:3]
    assert "site3.example" not in json.dumps(made)
    # The rest were not named, so they are not remembered as named.
    assert _named(_note(call, "Second page", links[3])) == [links[3]]


def test_an_address_is_named_once_to_a_caller(served) -> None:
    _root, call = served
    assert _named(_note(call, "Reef review", ARTICLE)) == [ARTICLE]
    assert FIELD not in _note(call, "Second review", ARTICLE)


def test_a_host_goes_quiet_after_three_addresses_and_speaks_again_after_one_became_a_source(served) -> None:
    root, call = served
    links = [f"https://forge.example.org/reef/pull/{number}" for number in range(6)]
    for number in range(3):
        assert _named(_note(call, f"Pull {number}", links[number])) == [links[number]]
    assert FIELD not in _note(call, "Pull 3", links[3])
    assert _named(_note(call, "Elsewhere", ARTICLE)) == [ARTICLE], "another host is not quiet"

    _source(root, call, links[1], "The second pull request")
    assert _named(_note(call, "Pull 4", links[4])) == [links[4]]


def test_the_host_limit_counts_the_addresses_of_the_same_reply(served) -> None:
    _root, call = served
    links = [f"https://forge.example.org/reef/pull/{number}" for number in range(5)]
    assert len(_named(_note(call, "Two pulls", " ".join(links[:2])))) == 2
    assert _named(_note(call, "Three pulls", " ".join(links[2:]))) == [links[2]]


def test_the_memory_lasts_a_day_and_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = SimpleNamespace(now=1000.0)
    memory = cited_addresses.Memory(clock=lambda: clock.now)
    memory.remember("a", "host")
    assert memory.holds("a")
    clock.now += cited_addresses.MEMORY_SECONDS
    assert not memory.holds("a")
    for number in range(cited_addresses.MEMORY_LIMIT + 5):
        memory.remember(str(number), "host")
    assert len(memory) == cited_addresses.MEMORY_LIMIT
    assert not memory.holds("4") and memory.holds("5")


def test_the_memory_keeps_no_address(served) -> None:
    _root, call = served
    _note(call, "Reef review", ARTICLE)
    kept = repr(vars(cited_addresses._MEMORY))
    assert len(cited_addresses._MEMORY) == 1 and "journal" not in kept and "owner" not in kept


def test_a_long_address_is_cut_and_the_text_keeps_its_ceiling(served) -> None:
    _root, call = served
    made = _note(call, "Long review", f"See {ARTICLE}?q={'x' * 500} there.")
    (address,) = _named(made)
    assert len(address) == cited_addresses.MAX_ADDRESS_CHARS == 300
    assert max(len(cited_addresses.guidance(value).encode()) for value in ("advisory", "silent")) <= 320
    assert cited_addresses.guidance("off") is None


# --- 2.4: the write never depends on it ------------------------------------------------------------------------------


def test_an_index_that_cannot_answer_names_nothing_and_starts_no_repair(served, monkeypatch: pytest.MonkeyPatch) -> None:
    root, call = served
    repairs: list[object] = []
    monkeypatch.setattr(lexstore.LexicalStore, "catalogue_current", lambda _self: False)
    monkeypatch.setattr(
        lexstore, "_schedule_repair",
        lambda *_a, cause=None, **_k: repairs.append(cause),
    )
    made = _note(call, "Reef review", ARTICLE)
    assert made["path" if "path" in made else "user_summary"] and FIELD not in made
    assert lexstore.RepairCause.DUPLICATE_INDEX_NOT_CURRENT not in repairs
    assert len(cited_addresses._MEMORY) == 0
    assert root.exists()


def test_a_page_that_waits_for_the_index_makes_it_unable_to_answer(served, monkeypatch: pytest.MonkeyPatch) -> None:
    """The passive lookup applies nothing: it may not write to the index, so it says that it cannot answer."""
    root, _call = served
    store = lexstore.get_store(root)
    monkeypatch.setattr(store, "_payload_pending", {"Sources/waiting.md"})
    monkeypatch.setattr(store, "retry_payload_commits", lambda: pytest.fail("the lookup wrote to the index"))
    with library_scope():
        assert lexstore.indexed_source_urls(root, [ARTICLE]) is None
        assert lexstore.host_source_urls(root, "journal.example.org", limit=5) is None


@pytest.mark.parametrize("fault", ["parse", "lookup"])
def test_a_fault_leaves_the_write_and_its_reply(served, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    def broken(*_args, **_kwargs):
        raise RuntimeError("an invented fault")

    _root, call = served
    if fault == "parse":
        monkeypatch.setattr(markdown_regions, "web_addresses", broken)
    else:
        monkeypatch.setattr(lexstore, "indexed_source_urls", broken)
    made = _note(call, "Reef review", ARTICLE)
    assert FIELD not in made and "sync" not in made
    assert ARTICLE in json.dumps(call("read_page", {"page": "Reef review"}))


def _state(body: str, *, compiled: bool = True, page_type: str | None = "insight"):
    return SimpleNamespace(body=body, structurally_compiled=compiled, page_type=page_type, frontmatter={}, path="Notes/n.md")


def _block(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str, *, indexed, readable=None, previous=None):
    """The step over an invented index: `indexed` answers for its rows and `readable` for the Sources behind them."""
    monkeypatch.setattr(lexstore, "indexed_source_urls", indexed)
    monkeypatch.setattr(duplicates, "sources_by_url", readable or (lambda *_a, **_k: (None, True)))
    with library_scope():
        return cited_addresses.block(tmp_path, _state(body), previous=previous)


def _one_page_each(_root, urls):
    return dict.fromkeys(urls, ("Sources/one.md",))


def test_the_time_limit_names_only_what_was_found_before_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(cited_addresses, "_now", lambda: clock.now)

    def slow(*_args, **_kwargs):
        clock.now += cited_addresses.TIME_LIMIT_SECONDS * 0.6
        return None, True

    links = [f"https://site{number}.example.org/page" for number in range(3)]
    found = _block(monkeypatch, tmp_path, " ".join(links), indexed=_one_page_each, readable=slow)
    assert found["addresses"] == links[:2]


def test_an_index_that_stops_answering_halfway_names_nothing(served, monkeypatch: pytest.MonkeyPatch) -> None:
    _root, call = served
    asked: list[str] = []
    answer = lexstore.LexicalStore.paths_where

    def halfway(self, sql, *values):
        if sql is not lexstore._SOURCE_URL_PATHS_SQL:
            return answer(self, sql, *values)
        asked.extend(values)
        return [] if len(asked) == 1 else None

    monkeypatch.setattr(lexstore.LexicalStore, "paths_where", halfway)
    assert FIELD not in _note(call, "Reef review", "https://a.example.org/x https://b.example.org/y")
    assert len(asked) == 2 and len(cited_addresses._MEMORY) == 0


def test_at_most_eight_addresses_are_looked_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def indexed(root, urls):
        asked.extend(urls)
        return _one_page_each(root, urls)

    links = " ".join(f"https://site{number}.example.org/page" for number in range(20))
    held = duplicates.SameUrl(sources=(), count=1), True
    assert _block(monkeypatch, tmp_path, links, indexed=indexed, readable=lambda *_a, **_k: held) is None
    assert len(asked) == cited_addresses.MAX_LOOKUPS == 8


@pytest.mark.parametrize("filler", ["word " * 10_001, "\u7389" * 200_000], ids=["words", "unspaced"])
@pytest.mark.parametrize("long_page", ["after", "before"])
def test_a_page_over_the_size_limit_is_not_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, long_page: str, filler: str
) -> None:
    parsed: list[str] = []
    monkeypatch.setattr(markdown_regions, "web_addresses", lambda text: parsed.append(text) or (ARTICLE,))
    text = f"{ARTICLE}\n\n{filler}"
    after, before = (text, None) if long_page == "after" else (ARTICLE, _state(text.replace("slow", "fast")))
    assert _block(monkeypatch, tmp_path, after, previous=before, indexed=_one_page_each) is None
    assert filler not in "".join(parsed)


def test_a_write_that_adds_no_address_is_not_parsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(markdown_regions, "web_addresses", lambda _text: pytest.fail("the page was parsed"))
    fail = lambda *_a, **_k: pytest.fail("the index was read")  # noqa: E731
    assert _block(monkeypatch, tmp_path, "No address here.", indexed=fail) is None
    before = _state(f"See {ARTICLE}.\n")
    assert _block(monkeypatch, tmp_path, f"See {ARTICLE}.\nOne more line.\n", previous=before, indexed=fail) is None


def test_a_queued_save_and_a_batch_get_no_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fail = lambda *_a, **_k: pytest.fail("the index was read")  # noqa: E731
    with monkeypatch.context() as replaying:
        replaying.setattr(write_intake, "intake_replay_running", lambda: True)
        assert _block(replaying, tmp_path, ARTICLE, indexed=fail) is None
    with due_state.batch_scope(tmp_path):
        assert _block(monkeypatch, tmp_path, ARTICLE, indexed=fail) is None


# --- 2.5: callers ----------------------------------------------------------------------------------------------------


def _as(audience: str) -> RequestPrincipal:
    return RequestPrincipal(audience_id=audience, surface="mcp", issuer_family="example-issuer")


def test_a_source_that_the_caller_may_not_read_is_not_disclosed(served, monkeypatch: pytest.MonkeyPatch) -> None:
    root, call = served
    url = "https://journal.example.org/reefs/held"
    with library_scope():
        _source(root, call, url)
        assert cited_addresses.block(root, _state(url)) is None
    monkeypatch.setattr(duplicates, "withheld", lambda _root, _rel: True)
    with request_scope(_as("reader-a")):
        hidden = cited_addresses.block(root, _state(url))
        absent = cited_addresses.block(root, _state(f"{url}-absent"))
    assert hidden == {"addresses": [url], "disposition": hidden["disposition"]}
    assert absent == {"addresses": [f"{url}-absent"], "disposition": hidden["disposition"]}


def test_a_quiet_host_does_not_speak_for_a_source_that_the_caller_may_not_read(
    served, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, call = served
    links = [f"https://forge.example.org/reef/pull/{number}" for number in range(5)]
    with request_scope(_as("reader-a")):
        for link in links[:3]:
            assert cited_addresses.block(root, _state(link)) is not None
    _source(root, call, links[1])
    monkeypatch.setattr(duplicates, "withheld", lambda _root, _rel: True)
    with request_scope(_as("reader-a")):
        assert cited_addresses.block(root, _state(links[3])) is None


def test_the_memory_of_one_caller_does_not_change_the_reply_of_another(served) -> None:
    root, _call = served
    with request_scope(_as("reader-a")):
        assert cited_addresses.block(root, _state(ARTICLE)) is not None
        assert cited_addresses.block(root, _state(ARTICLE)) is None
    with request_scope(_as("reader-b")):
        assert cited_addresses.block(root, _state(ARTICLE)) is not None


# --- the reply -------------------------------------------------------------------------------------------------------


def _reply(leaf_block: object, detail: str = "compact") -> dict:
    leaf = {"path": "Notes/n.md", "creation": {"mutated": True, "written_paths": ["Notes/n.md"]}}
    if leaf_block is not None:
        leaf["creation"][FIELD] = leaf_block
    terminal = mutation_terminal.committed_terminal(
        leaf, request_id="11111111-1111-4111-8111-111111111111", receipt_id="receipt-example", idempotency_key=None,
    )
    with library_scope():
        return mutation_terminal.project_terminal(terminal, detail)


GOOD = {"addresses": [ARTICLE], "disposition": "silent"}


@pytest.mark.parametrize("block", [
    {**GOOD, "addresses": []}, {**GOOD, "addresses": [ARTICLE] * 4}, {**GOOD, "addresses": ["x" * 301]},
    {**GOOD, "addresses": [7]}, {**GOOD, "addresses": ARTICLE}, {**GOOD, "disposition": "loud"}, "text",
])
def test_the_reply_drops_a_malformed_block(block: object) -> None:
    assert _reply(GOOD)[FIELD]["addresses"] == [ARTICLE]
    assert FIELD not in _reply(block)


def test_the_legacy_detail_and_the_diagnostics_leave_the_block_out() -> None:
    assert FIELD not in json.dumps(_reply(GOOD, "legacy"))
    full = _reply(GOOD, "full")
    assert full[FIELD]["addresses"] == [ARTICLE]
    assert FIELD not in json.dumps(full["diagnostics"])


def test_the_outcome_sentence_does_not_change() -> None:
    with_line, without = _reply(GOOD), _reply(None)
    assert with_line.pop(FIELD)
    assert with_line == without


# --- the switch ------------------------------------------------------------------------------------------------------


_VOLATILE = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{12,}")


def _settled(reply: dict) -> str:
    """The reply's exact bytes, with the ids and digests that differ between two vaults blanked."""
    text = json.dumps(reply, ensure_ascii=False)
    for value in {reply.get("id"), reply.get("unit_id")} - {None}:
        text = text.replace(str(value), "<id>")
    return _VOLATILE.sub("<v>", text)


def _saves(root: Path, call, text: str) -> list[str]:
    made = _note(call, "Reef review", text)
    observed = call("add_observation", {
        "note": "Reef review", "category": "finding", "unlinked_reason": ALONE, "text": f"Again. {text}",
    })
    assert "error" not in observed, observed
    return [_settled(reply).replace(str(root), "<vault>") for reply in (made, observed)]


@pytest.mark.parametrize(("setting", "text"), [
    (None, f"See {ARTICLE}."), ("off", f"See {ARTICLE}."), ("yes", f"See {ARTICLE}."), ("on", "No address here."),
], ids=["unset", "off", "another value", "on without an address"])
def test_a_reply_without_the_line_is_byte_for_byte_the_reply_without_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str | None, text: str
) -> None:
    """The same saves, once with the step and once in a build where the step and its projection do not exist."""
    from evermatter import semantic_writes

    replies = []
    for arm in ("with", "without"):
        with monkeypatch.context() as patched:
            monkeypatch.delenv(SWITCH, raising=False)
            if setting is not None:
                monkeypatch.setenv(SWITCH, setting)
            (tmp_path / arm).mkdir()
            root, call = _served(tmp_path / arm, patched)
            patched.delenv("EVERMATTER_LEXICAL_BACKEND", raising=False)
            assert lexstore.get_store(root).rebuild_atomic()
            if arm == "without":
                patched.setattr(semantic_writes, "_unsaved_addresses_block", lambda *_a, **_k: None)
                patched.setattr(mutation_terminal, "_unsaved_addresses_projection", lambda _leaf: None)
            due_state.reset_emission_state()
            replies.append(_saves(root, call, text))
    assert replies[0] == replies[1]
    assert FIELD not in "".join(replies[0])


def test_the_step_does_no_work_while_it_is_off(served, monkeypatch: pytest.MonkeyPatch) -> None:
    _root, call = served
    monkeypatch.delenv(SWITCH)
    monkeypatch.setattr(cited_addresses, "block", lambda *_a, **_k: pytest.fail("the step ran"))
    monkeypatch.setattr(mutation_terminal, "_unsaved_addresses_guidance", lambda *_a: pytest.fail("the reply asked"), raising=False)
    assert FIELD not in _note(call, "Reef review", ARTICLE)


@pytest.mark.parametrize("switch", ["on", "off"])
def test_the_service_warms_the_address_reader_only_while_the_setting_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, switch: str
) -> None:
    """The first parse of a process compiles its patterns. In a save that alone would pass the time limit."""
    from evermatter import commands, server_runtime

    parsed: list[str] = []
    monkeypatch.setattr(markdown_regions, "web_addresses", lambda text: parsed.append(text) or ())
    monkeypatch.setattr(commands, "_op_activate_context_body", lambda *_a, **_k: {})
    monkeypatch.delenv("EVERMATTER_DISABLE_WARMUP", raising=False)
    monkeypatch.setenv(SWITCH, switch)
    server_runtime._warm_request_path(tmp_path)
    assert bool(parsed) == (switch == "on")


@pytest.mark.reads_repository_docs
def test_the_default_is_off_and_the_setting_is_documented(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SWITCH)
    assert not cited_addresses.enabled()
    monkeypatch.setenv(SWITCH, " ON ")
    assert cited_addresses.enabled()
    root = Path(__file__).parents[1]
    assert f"# {SWITCH}=" in (root / "env.example").read_text(encoding="utf-8")
    assert SWITCH in (root / "docs" / "deployment.md").read_text(encoding="utf-8")


def test_the_tool_list_does_not_change(served, monkeypatch: pytest.MonkeyPatch) -> None:
    from evermatter import server as server_module

    def listed() -> str:
        tools = asyncio.run(server_module.build_server(require_auth=False).list_tools())
        return json.dumps([tool.to_mcp_tool().model_dump(mode="json") for tool in tools], sort_keys=True)

    on = listed()
    monkeypatch.setenv(SWITCH, "off")
    assert on == listed() and FIELD not in on


# --- store mode ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("worker", [True, False], ids=["request-worker", "store-thread"])
def test_a_store_mode_save_names_the_address_on_both_paths(stored, monkeypatch: pytest.MonkeyPatch, worker: bool) -> None:
    monkeypatch.setattr(prominence, "resolve", prominence.resolve)
    worker_writes(monkeypatch, worker)
    saved = "https://journal.example.org/reefs/kept"
    alone = {"relation_disposition": "reviewed_none", "relation_review_reason": ALONE}
    with store_thread(stored):
        source = store_call(stored, "capture_source", title="Kept article", content="The kept text.",
                            source_type="article", url=saved)
        assert "error" not in source, source
        made = store_call(stored, "remember", title="Reef review", status="draft", **alone,
                          content=f"## Observations\n\n- [finding] See {ARTICLE} and {saved}.\n")
        again = store_call(stored, "remember", title="Second review", status="draft", **alone,
                           content=f"## Observations\n\n- [finding] See {ARTICLE}.\n")
        observed = store_call(stored, "observe_memory", operation="add", path=made["path"], category="finding",
                              content=f"See {ARTICLE}/second.", **alone)
        monkeypatch.setenv(SWITCH, "off")
        silent = store_call(stored, "remember", title="Third review", status="draft", **alone,
                            content=f"## Observations\n\n- [finding] See {ARTICLE}/third.\n")
    assert _named(made) == [ARTICLE], made
    assert FIELD not in again
    assert _named(observed) == [f"{ARTICLE}/second"], observed
    assert FIELD not in silent
    assert all("sync" not in reply for reply in (made, again, observed, silent))


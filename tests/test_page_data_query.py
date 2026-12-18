"""`dataset.query` over the data blocks of a saved HTML page, and `search` and one-row paths on JSON files.

Each test builds a saved page from invented content and calls the command door the way an agent does.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_restricted_refusal_floor import EXTERNAL, _restrict_external

from evermatter import commands, media_store, query_data, writer_lease
from evermatter.governance import egress
from evermatter.governance.principal import request_scope

PAGE = "Knowledge Base/Evidence/Site/bakery.html"

# A dashboard whose visible text says 0 where its data holds the figures: short sections, counters that read 0,
# a thousand and a half members under numeric keys, and a figure inside an object inside a list inside a string.
STATE = {
    "sections": [{"title": "Overview", "orders": 0, "visits": 0}],
    "feed": json.dumps({"widgets": [{"kind": "tile", "stats": {"label": "Weekly loaves", "figure": {"amount": 4812}}}]}),
    "catalogue": {str(n): {"sku": f"bun-{n}", "stock": n} for n in range(1500)},
    "sku_total": 1500,
    "tags": json.dumps(["crumb", "crust"]),
}


def _script(content: str, kind: str = "application/json") -> str:
    return f'<script type="{kind}">{content}</script>'


def _save(vault: Path, *blocks: str, rel: str = PAGE, extra: str = "") -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"<html><body><p>Orders today: 0</p>{extra}{''.join(blocks)}</body></html>", encoding="utf-8")
    return rel


def _ask(vault: Path, rel: str = PAGE, **arguments):
    return commands.op_query_dataset(vault, path=rel, **arguments)


def _refusal(vault: Path, rel: str = PAGE, **arguments) -> str:
    with pytest.raises(ValueError) as caught:  # noqa: PT011 - the text is the contract
        _ask(vault, rel, **arguments)
    return str(caught.value)


def test_the_look_lists_each_name_once_and_counts_numeric_ones(vault: Path) -> None:
    """Without the look an agent searches by the page's words and misses data that is named otherwise."""
    _save(vault, _script(json.dumps(STATE)))

    reply = _ask(vault)

    (block,) = reply["rows"]
    assert block["block"] == "block1" and block["bytes"] > 0
    assert {"widgets", "stats", "figure", "amount", "sku"} <= set(block["names"])
    assert len(block["names"]) == len(set(block["names"])) and block["numeric_names"] == 1500
    assert block["names_left_out"] == 0 and "search" in reply["summary"]


def test_a_search_finds_a_figure_and_its_exact_path_reads_it(vault: Path) -> None:
    """The figure lives only in the data, inside a string; a path that cannot be read back is no help."""
    _save(vault, _script(json.dumps(STATE)))

    first = _ask(vault, search="figure")["rows"][0]
    assert first["path"] == "block1.feed.widgets.0.stats.figure.amount" and first["value"] == 4812

    assert _ask(vault, record_path=first["path"])["rows"] == [{"value": 4812}]
    assert _ask(vault, record_path="block1.feed.widgets.0.stats.figure")["rows"] == [{"amount": 4812}]


def test_a_word_with_a_thousand_matches_is_one_entry_with_the_full_count(vault: Path) -> None:
    """Listing every member would hide the answer and pass the reply limit."""
    _save(vault, _script(json.dumps(STATE)))

    reply = _ask(vault, search="sku")

    assert [row["members"] for row in reply["rows"]] == [1, 1500] and reply["matched_members"] == 1501
    assert [row["pattern"] for row in reply["rows"]] == ["block1.sku_total", "block1.catalogue.*.sku"]
    assert "1,501" in reply["summary"]


def test_entries_with_the_fewest_steps_come_first_and_limit_counts_entries(vault: Path) -> None:
    """A total sits above its details, and a page of entries must not skip one."""
    state = {"total": 9, "groups": {"a": {"total": 4}, "b": {"deeper": {"total": 5}}}}
    _save(vault, _script(json.dumps(state)))

    everything = _ask(vault, search="total")["rows"]
    assert [row["path"] for row in everything] == [
        "block1.total", "block1.groups.a.total", "block1.groups.b.deeper.total",
    ]
    second = _ask(vault, search="total", limit=1, offset=1)
    assert [row["path"] for row in second["rows"]] == ["block1.groups.a.total"]
    assert second["truncated"] is True and second["total_matched"] == 3


def test_a_search_with_no_match_says_so_and_points_to_the_look(vault: Path) -> None:
    """A bare empty list reads as "no such figure" when the data may use another word."""
    _save(vault, _script(json.dumps(STATE)))

    reply = _ask(vault, search="zzz-nothing")

    assert reply["rows"] == [] and "another word" in reply["summary"] and "list the names" in reply["summary"]


def test_arguments_that_do_not_go_together_are_refused_by_name(vault: Path) -> None:
    """A filter beside a search, or any argument on a page's look, must not be dropped without a word."""
    _save(vault, _script(json.dumps(STATE)))
    csv = vault / "Knowledge Base/Evidence/Site/orders.csv"
    csv.write_text("day,count\nmon,3\n", encoding="utf-8")

    assert "filters" in _refusal(vault, search="loaf", filters=[{"column": "a", "op": "eq", "value": 1}])
    assert "limit" in _refusal(vault, limit=5)
    assert "record_path" in _refusal(vault, aggregate="count")
    assert "CSV" in _refusal(vault, "Knowledge Base/Evidence/Site/orders.csv", search="mon")
    assert _ask(vault, record_path="block1.sections", filters=[{"column": "title", "value": "Overview"}])["total_matched"] == 1


def test_a_broken_block_does_not_hide_a_valid_one(vault: Path) -> None:
    """One bad block must not make the page's other data unreachable or pass as absent."""
    deep = "[" * 70 + "]" * 70
    _save(vault, _script(json.dumps({"loaves": 3})), _script("{not json"), _script(""), _script(deep))

    reply = _ask(vault)
    by_block = {row["block"]: row for row in reply["rows"]}

    assert by_block["block1"]["names"] == ["loaves"]
    assert all("not_readable" in by_block[name] for name in ("block2", "block3", "block4"))
    assert any("block2 is not readable" in warning for warning in reply["warnings"])
    assert _ask(vault, search="loaves")["rows"][0]["path"] == "block1.loaves"


def test_only_json_typed_scripts_are_data_blocks_in_page_order(vault: Path) -> None:
    """Counting a code script as a block would number the real blocks wrongly."""
    _save(
        vault,
        _script("var a = 1;", "text/javascript"),
        _script(json.dumps({"first": 1}), "application/ld+json"),
        _script("", "module"),
        _script(json.dumps({"second": 2}), "text/json"),
    )

    rows = _ask(vault)["rows"]
    assert [(row["block"], row["type"]) for row in rows] == [("block1", "application/ld+json"), ("block2", "text/json")]
    assert _ask(vault, search="second")["rows"][0]["path"] == "block2.second"


def test_a_page_with_no_data_block_says_so(vault: Path) -> None:
    """An empty answer would read as "the page has no such figure"."""
    _save(vault, _script("var a = 1;", "text/javascript"))

    assert "no JSON data block" in _refusal(vault)


def test_strings_that_hold_objects_are_read_to_three_levels_and_arrays_stay_strings(vault: Path) -> None:
    """A fourth level, or a string array, expanded would turn quoted text into data."""
    level4 = json.dumps({"depth": "four"})
    state = {"one": json.dumps({"two": json.dumps({"three": json.dumps({"cut": level4})})}), "list": '["x", "y"]'}
    _save(vault, _script(json.dumps(state)))

    assert _ask(vault, record_path="block1.one.two.three.cut")["rows"] == [{"value": level4}]
    assert _ask(vault, record_path="block1.list")["rows"] == [{"value": '["x", "y"]'}]


def test_the_page_is_read_again_on_each_call(vault: Path) -> None:
    """A kept copy of the data would answer from a page that was saved again."""
    _save(vault, _script(json.dumps({"visits": 1})))
    assert _ask(vault, search="visits")["rows"][0]["value"] == 1

    _save(vault, _script(json.dumps({"visits": 7})))

    assert _ask(vault, search="visits")["rows"][0]["value"] == 7


def test_a_look_and_a_search_of_a_large_page_stay_within_the_reply_limit(vault: Path) -> None:
    """A page with thousands of names must still answer, and say how many names it left out."""
    state = {f"field_{n}": {f"inner_{n}_{m}": m for m in range(4)} for n in range(3000)}
    _save(vault, _script(json.dumps(state)))

    look = _ask(vault)
    search = _ask(vault, search="inner_2999")

    assert len(json.dumps(look)) <= query_data.MAX_RESPONSE_BYTES
    assert look["rows"][0]["names_left_out"] > 0 and str(look["rows"][0]["names_left_out"]) in look["summary"]
    assert len(json.dumps(search)) <= query_data.MAX_RESPONSE_BYTES and search["matched_members"] == 4


def test_a_card_number_or_credential_in_a_block_comes_back_on_no_path(vault: Path) -> None:
    """A page's data is the one place its text's removal of secrets does not reach."""
    card, key = "4111 1111 1111 1111", "sk-abcdefghijklmnopqrstuvwxyz0123456789"
    state = {
        "meta": {"api_key": key, "card": card, "owner": "bakery"},
        "people": [{"token": key}, {"token": key}],
        key: "named by a credential",
    }
    _save(vault, _script(json.dumps(state)))

    replies = [
        _ask(vault),
        _ask(vault, search="meta"),
        _ask(vault, search="1111"),
        _ask(vault, search="abcdefghij"),
        _ask(vault, search="named"),
        _ask(vault, record_path="block1.meta"),
        _ask(vault, record_path="block1.people", aggregate="distinct:token"),
        _ask(vault, record_path="block1.people", aggregate="profile"),
    ]

    # A search's summary repeats the caller's own text, so only what the page returned is checked.
    text = json.dumps([{key: value for key, value in reply.items() if key != "summary"} for reply in replies])
    assert card not in text and "4111" not in text and "abcdefghij" not in text
    assert _ask(vault, search="named")["rows"][0]["path"] is None


def test_a_closed_page_answers_like_a_missing_path(vault: Path) -> None:
    """A caller who may not read the page must not learn that it exists, whatever it asks."""
    rel = "Knowledge Base/Notes/Hidden/closed.html"
    _save(vault, _script(json.dumps(STATE)), rel=rel)
    _restrict_external(vault, folder="Hidden", ceiling=egress.LEVEL_NONE)
    command = next(item for item in commands.PRODUCT_COMMANDS if item.name == "query_dataset")

    def refusal(target: str, **arguments) -> str:
        with request_scope(EXTERNAL), pytest.raises(Exception) as caught:  # noqa: PT011 - compared as text
            writer_lease.invoke_command(command, vault, path=target, **arguments)
        return str(caught.value).replace(target, "<target>")

    missing = refusal("Knowledge Base/Notes/Hidden/absent.html")
    assert "NOT_FOUND" in missing
    for arguments in ({}, {"search": "figure"}, {"record_path": "block1.sections"}):
        assert refusal(rel, **arguments) == missing


def test_a_store_that_cannot_be_reached_is_not_reported_as_missing(vault: Path, monkeypatch) -> None:
    """A page whose original is stored away would read as deleted, and the agent would save it again."""
    _save(vault, _script(json.dumps(STATE)))

    def unreachable(*_args, **_kwargs):
        raise media_store.MediaStoreError("MEDIA_STORE_UNAVAILABLE", "the store did not answer")

    monkeypatch.setattr(media_store, "read_original_bytes", unreachable)
    stored_away = _refusal(vault, search="figure")
    absent = _refusal(vault, "Knowledge Base/Evidence/Site/absent.html", search="figure")

    assert "ORIGINAL_UNAVAILABLE" in stored_away and "not missing" in stored_away
    assert "ORIGINAL_UNAVAILABLE" not in absent and "NOT_FOUND" in absent


def _json_file(vault: Path, content: object, rel: str = "Knowledge Base/Evidence/Site/state.json") -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")
    return rel


def test_a_path_to_an_object_or_a_value_gives_one_row_and_a_null_is_not_missing(vault: Path) -> None:
    """Today such a path answers "did not resolve to a JSON array", and a null member reads as absent."""
    rel = _json_file(vault, {"shop": {"name": "Crumb", "closed": None, "hours": [1, 2]}})

    assert _ask(vault, rel, record_path="shop")["rows"] == [{"name": "Crumb", "closed": None, "hours": [1, 2]}]
    assert _ask(vault, rel, record_path="shop.name")["rows"] == [{"value": "Crumb"}]
    assert _ask(vault, rel, record_path="shop.closed")["rows"] == [{"value": None}]
    assert _ask(vault, rel, record_path="shop.hours")["total_rows"] == 2
    assert "did not resolve" in _refusal(vault, rel, record_path="shop.absent")


def test_a_filter_on_a_json_file_without_a_record_path_finds_its_rows(vault: Path) -> None:
    """A JSON file that holds a list of rows must keep answering a filter without a record_path."""
    rel = _json_file(vault, [{"day": "mon", "loaves": 3}, {"day": "tue", "loaves": 5}])

    reply = _ask(vault, rel, filters=[{"column": "day", "value": "tue"}])

    assert reply["rows"] == [{"day": "tue", "loaves": 5}]


def test_a_page_over_the_byte_limit_is_refused_with_its_reason(vault: Path, monkeypatch) -> None:
    """A very large page must answer within the limits and name the limit, as a large data file does."""
    _save(vault, _script(json.dumps(STATE)))
    monkeypatch.setattr(query_data, "MAX_FILE_BYTES", 2000)

    assert "byte limit" in _refusal(vault, search="figure")


def test_search_on_a_json_file_keeps_strings_as_strings(vault: Path) -> None:
    """Reading a string as data is for a page's blocks only; a file's strings are its values."""
    rel = _json_file(vault, {"feed": json.dumps({"stats": {"figure": 4812}}), "figure": 3})

    reply = _ask(vault, rel, search="stats")

    assert [row["path"] for row in reply["rows"]] == ["feed"]
    assert reply["rows"][0]["value"] == json.dumps({"stats": {"figure": 4812}})


def test_other_calls_on_data_files_and_the_shared_loader_are_unchanged() -> None:
    """Datasets are stored by their suffix, and Records and episodes need a list for their rows."""
    assert ".html" not in query_data.ALLOWED_SUFFIXES
    with pytest.raises(query_data.QueryDataError) as caught:
        query_data.load_rows_bytes(b'{"shop": {"name": "Crumb"}}', ".json", "shop")
    assert caught.value.code == "BAD_RECORD_PATH"

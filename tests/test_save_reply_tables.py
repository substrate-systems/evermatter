"""A save reply names the tables of the data file it kept (OpenSpec start-records-from-saved-files, task 1.1).

Each case saves an invented export through `preserve_stream`, the path that save_evidence and every upload door share,
and reads the reply that the caller gets back. The card that other readers can find must stay as it was.
"""

from __future__ import annotations

import io
import json

import pytest
from test_collection_store_writer import store as store  # noqa: F401 - the fixture, by name

from evermatter import envelope, preserve, table_calls
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope

OWNER = owner_principal(surface="mcp")
VENUES = [{"id": f"v{n}", "name": f"Hall {n}"} for n in range(4)]
GAMES = [{"round": n, "home": "v1", "away": "v2", "kickoff": f"2026-03-{n + 1:02d}T15:00"} for n in range(18)]


def save(root, filename, data, *, bound=None):
    """The reply an owner gets for one saved file; `bound` serves the call from that store, as a served request is."""
    with request_scope(OWNER):
        if bound is None:
            return preserve.preserve_stream(root, scope="Club", category="exports", filename=filename,
                                            stream=io.BytesIO(data)), None
        with preview_store(bound.root, bound.handle):
            result = preserve.preserve_stream(root, scope="Club", category="exports", filename=filename,
                                              stream=io.BytesIO(data))
    return result, (root / result.sidecar_path).read_text(encoding="utf-8")


def preview_of(listed):
    """The import request inside a listed table's preview call, whatever the serving surface names the tool."""
    args = listed["preview"]["args"]
    return args.get("import_request") or args["arguments"]["import_request"]


def test_nested_tables_under_unfamiliar_names_are_listed_largest_first(store):
    data = json.dumps({"liste": VENUES, "season": {"label": "spring", "games": GAMES}}).encode()
    result, page = save(store.root, "fixtures.json", data, bound=store)
    tables = result.as_dict()["tables"]
    assert [(row["rows_path"], row["rows"]) for row in tables["listed"]] == [("season.games[]", 18), ("liste[]", 4)]
    assert tables["more"] == 0
    assert preview_of(tables["listed"][0]) == {
        "mode": "preview", "source_ref": result.path, "mapping": {"rows": "season.games[]"}}
    # The card keeps today's shape: it names the one array that query_dataset reads, and no table path.
    assert "season.games" not in page and "liste[]" not in page


def test_a_list_of_plain_values_is_not_a_table(store):
    result, _ = save(store.root, "labels.json", json.dumps(["red", "green", "blue"]).encode(), bound=store)
    assert "tables" not in result.as_dict()


def test_a_reply_lists_twenty_tables_and_counts_the_rest(store):
    document = {f"group{n}": [{"id": i} for i in range(2 + n)] for n in range(23)}
    result, _ = save(store.root, "groups.json", json.dumps(document).encode(), bound=store)
    tables = result.as_dict()["tables"]
    assert len(tables["listed"]) == 20 and tables["more"] == 3
    assert tables["listed"][0] == {**tables["listed"][0], "rows_path": "group22[]", "rows": 24}


def test_a_file_over_the_inspection_limit_is_saved_with_the_preview_of_the_whole_file(store):
    rows = [{"id": n, "note": "x" * 200} for n in range(6000)]
    data = json.dumps(rows).encode()
    assert len(data) > 1024 * 1024
    result, _ = save(store.root, "big.json", data, bound=store)
    tables = result.as_dict()["tables"]
    assert tables["listed"] is None and "not listed" in tables["text"]
    request = tables["preview"]["args"].get("import_request") or tables["preview"]["args"]["arguments"]["import_request"]
    assert request == {"mode": "preview", "source_ref": result.path}
    # A preview parses a JSON file whole to list its tables, so the reply states the size it does that up to.
    assert "up to 8 MiB" in tables["text"] and "mapping.rows" in tables["text"]


@pytest.mark.parametrize("data", [b'{"rows": [{"id": 1}, ', b"\xff\xfe"], ids=["truncated", "encoding"])
def test_a_file_that_does_not_parse_is_saved_without_tables(store, data):
    result, _ = save(store.root, "broken.json", data, bound=store)
    assert result.as_dict()["state"] == "stored" and "tables" not in result.as_dict()


def test_a_vault_without_a_collection_store_names_the_tables_without_a_call(vault):
    data = json.dumps({"liste": VENUES, "season": {"games": GAMES}}).encode()
    result, _ = save(vault, "fixtures.json", data)
    tables = result.as_dict()["tables"]
    assert [(row["rows_path"], row["rows"]) for row in tables["listed"]] == [("season.games[]", 18), ("liste[]", 4)]
    assert all("preview" not in row for row in tables["listed"])


def test_csv_rows_are_one_table_and_tsv_has_no_importer(store):
    csv_result, _ = save(store.root, "loans.csv", b"id,title\n1,Atlas\n2,Herbal\n3,Maps\n", bound=store)
    [csv_table] = csv_result.as_dict()["tables"]["listed"]
    assert (csv_table["rows_path"], csv_table["rows"]) == (None, 3)
    assert preview_of(csv_table) == {"mode": "preview", "source_ref": csv_result.path}
    tsv_result, _ = save(store.root, "loans.tsv", b"id\ttitle\n1\tAtlas\n2\tHerbal\n", bound=store)
    [tsv_table] = tsv_result.as_dict()["tables"]["listed"]
    assert tsv_table["rows"] == 2 and "preview" not in tsv_table


#: What the lead of the text lets the agent do under each capture setting; a setting added to the range needs its own.
KEEPS = {
    "silent": ("without asking", "a request to keep or save the file is not that"),
    "advisory": ("propose keeping",),
    "off": ("only when the person asks",),
}


@pytest.mark.parametrize("setting", envelope.RANGES["proactive_capture"])
def test_the_text_leads_with_what_the_capture_setting_lets_the_agent_keep(store, setting, tmp_path, monkeypatch):
    """Defect: an agent without the skill saw the tables and the way to keep them, but never when to keep them."""
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    envelope.set_disposition("proactive_capture", setting)
    result, _ = save(store.root, "loans.csv", b"id,title\n1,Atlas\n2,Herbal\n3,Maps\n", bound=store)
    lead, _, rest = result.as_dict()["tables"]["text"].partition(" This file holds 1 table.")
    assert lead.startswith(f"Capture is {setting}:") and all(words in lead for words in KEEPS[setting])
    assert rest.startswith(" To keep one as Records, send its preview")


def test_a_filing_reply_states_the_rule_once_for_all_its_files(store, tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    envelope.set_disposition("proactive_capture", "silent")
    filed = []
    for name in ("loans.csv", "members.csv"):
        path = f"Knowledge Base/Evidence/club/{name}"
        (store.root / path).parent.mkdir(parents=True, exist_ok=True)
        (store.root / path).write_bytes(b"id,title\n1,Atlas\n2,Herbal\n")
        filed.append((name, path, path))
    with request_scope(OWNER), preview_store(store.root, store.handle):
        tables = table_calls.filing_reply(store.root, filed)
    assert tables["text"].startswith("Capture is silent:") and tables["text"].count("Capture is") == 1
    assert [entry["text"].startswith("This file holds 1 table.") for entry in tables["files"]] == [True, True]


def test_text_holding_a_table_leads_with_the_rule_and_names_the_file_door(store, tmp_path, monkeypatch):
    """A text save keeps no file that an import reads, so its reply sends the agent to the door that keeps one."""
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    envelope.set_disposition("proactive_capture", "silent")
    with request_scope(OWNER), preview_store(store.root, store.handle):
        csv_text = table_calls.text_reply(store.root, "id,title\n1,Atlas\n2,Herbal\n3,Maps\n")
        json_text = table_calls.text_reply(store.root, json.dumps({"venues": VENUES, "games": GAMES}))
        uneven = table_calls.text_reply(store.root, "id,title\n1,Atlas, second edition\n")
        note = table_calls.text_reply(store.root, "Hi, thanks for the notes.\nSee you Tuesday, then.")
        shopping = table_calls.text_reply(store.root, "Milk, eggs\nBread, butter")
    assert csv_text["text"].startswith("Capture is silent:")
    assert "a table of 3 rows" in csv_text["text"] and "file name ending in .csv" in csv_text["text"]
    assert "2 tables, the largest of 18 rows" in json_text["text"] and "ending in .json" in json_text["text"]
    assert uneven is None and note is None and shopping is None


def test_a_filed_file_stored_beside_its_page_previews_through_the_stored_original(store):
    """Defect: a filing reply named the Source page of a file that adoption stored on its own, which a preview refuses."""
    from test_records_from_saved_files import send

    original = "Knowledge Base/Sources/Datasets/2026-12-05-loans.csv"
    (store.root / original).parent.mkdir(parents=True, exist_ok=True)
    (store.root / original).write_bytes(b"id,title\n1,Atlas\n2,Herbal\n")
    (store.root / f"{original}.md").write_text(f"---\ntype: source\ntitle: Loans\nevidence_file: {original}\n---\n",
                                                encoding="utf-8")
    with request_scope(OWNER):
        with preview_store(store.root, store.handle):
            tables = table_calls.filing_reply(store.root, [("loans.csv", f"{original}.md", original)])
        [listed] = tables["files"][0]["listed"]
        assert send(store, listed["preview"])["rows"]["total"] == 2

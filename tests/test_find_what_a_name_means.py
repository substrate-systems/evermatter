"""A read finds what a name means, or says which names are near and what to send.

Each call goes through the public MCP tools. Before this contract, a collection's folder name, a shortened title, a
row's link and an episode's id all refused, and no refusal named anything that the caller could send next.
Names and pages are invented.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from record_fixtures import LEDGER_MANIFEST_TEXT, ledger_item
from test_collection_field_admission import GUEST
from test_collection_inventory_errors import _planning_manifest
from test_collection_store_migration import X3, env  # noqa: F401
from test_governance_egress import write_rule, write_scope
from test_records_title_resolution import DATASET, migrated, served  # noqa: F401

from evermatter import graph_sync, page_names
from evermatter import server as server_module
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.commands import op_read_memory
from evermatter.governance.principal import request_scope
from evermatter.plan_memory import plan_memory
from evermatter.record_memory import record_memory

RECORDS = "Knowledge Base/Records"
NOTES = "Knowledge Base/Notes/Insights"
CREW = "Harbour checks in spring: what the crew found"


def ask(tool: str, arguments: dict[str, Any], *, times: int = 1) -> dict[str, Any]:
    """The reply of the public tool, a refusal in its compact form."""
    return ask_each(tool, *[arguments] * times)[-1]


def ask_each(tool: str, *calls: dict[str, Any]) -> list[dict[str, Any]]:
    """The replies to `calls` from one server, as a connected client gets them."""
    return converse(*((tool, lambda _replies, arguments=arguments: arguments) for arguments in calls))


def converse(*steps: tuple[str, Callable[[list[dict[str, Any]]], dict[str, Any]]]) -> list[dict[str, Any]]:
    """The replies to calls of several tools from one server; the arguments of each may use the replies before it."""

    async def scenario() -> list[dict[str, Any]]:
        async with Client(server_module.build_server(require_auth=False)) as client:
            replies: list[dict[str, Any]] = []
            for tool, arguments in steps:
                replies.append((await client.call_tool(tool, arguments(replies), raise_on_error=False)).structured_content)
            return replies

    # A server refuses to start while the graph workers of the one before it still run.
    deadline = time.monotonic() + 30
    while any(held._workers for held in list(graph_sync._COORDINATORS.values())):  # noqa: SLF001
        assert time.monotonic() < deadline, "the graph workers of the last server did not end"
        time.sleep(0.02)
    return asyncio.run(scenario())


def refusal(tool: str, arguments: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    reply = ask(tool, arguments, **kwargs)
    assert "error" in reply, reply
    return reply["error"]


@pytest.fixture
def harbour(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A vault of files that the public tools serve."""
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    return vault


def collection(root: Path, folder: str, title: str, number: int, *, slug: str | None = None) -> str:
    """A Records collection in `folder` with one row; its manifest path."""
    path = f"{RECORDS}/{folder}/_collection.md"
    text = LEDGER_MANIFEST_TEXT.replace("title: Publications ledger", f"title: {title}").replace(
        "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31", f"5e9d1e2f-8f0a-4b6c-9d21-{number:012d}")
    record_memory(root, "create", manifest_path=path, manifest_text=text, scaffold=True, why="seed")
    item = {**ledger_item(), **({"slug": slug} if slug else {})}
    record_memory(root, "append", collection=path, item=item, why="log it")
    return path


def page(root: Path, name: str, title: str, number: int = 1, *, folder: str = NOTES) -> str:
    rel = f"{folder}/{name}.md"
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(
        f'---\ntype: insight\nexomem_id: 00000000-0000-4000-8000-{number:012d}\ntitle: "{title}"\n---\n\n'
        f"# {title}\n\nThe crew looked at the quay.\n", encoding="utf-8")
    return rel


def hide(root: Path, *paths: str) -> None:
    (root / "Knowledge Base/_access.yaml").write_text(
        "excluded:\n" + "".join(f"  - {path.removeprefix('Knowledge Base/')}\n" for path in paths), encoding="utf-8")


# -- Collections --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["Harbour Checks", "harbour-checks", "HARBOUR_CHECKS"])
def test_a_collection_answers_to_its_folder_name_and_the_reply_says_which_was_read(harbour, name) -> None:
    path = collection(harbour, "Harbour Checks", "Quay inspections", 1, slug="quay")

    reply = ask("query_records", {"collection": name})

    assert [row["slug"] for row in reply["rows"]] == ["quay"], reply
    assert reply["read_as"] == f"No collection is titled “{name}”. This is “Quay inspections” ({path})."


def test_a_collection_answers_to_its_title_in_another_spelling(harbour) -> None:
    collection(harbour, "Quay", "Harbour Checks", 1, slug="quay")

    assert [row["slug"] for row in ask("query_records", {"collection": "harbour-checks"})["rows"]] == ["quay"]


def test_an_exact_title_wins_over_a_folder_of_that_name_and_says_nothing_more(harbour) -> None:
    collection(harbour, "Harbour Checks", "Quay inspections", 1, slug="folder")
    collection(harbour, "Other", "Harbour Checks", 2, slug="title")

    reply = ask("query_records", {"collection": "harbour checks"})

    assert [row["slug"] for row in reply["rows"]] == ["title"]
    assert "read_as" not in reply


def test_a_shortened_collection_title_is_refused_with_the_nearest_ones_and_each_answers(harbour) -> None:
    paths = [collection(harbour, "A", "Harbour Yard Checks", 1), collection(harbour, "B", "Port Harbour Checks", 2)]
    collection(harbour, "C", "Coffee tastings", 3)

    error = refusal("query_records", {"collection": "Harbour Checks"})

    assert error["code"] == "INVALID_COLLECTION_PATH"
    assert "“Harbour Yard Checks”" in error["message"] and "“Port Harbour Checks”" in error["message"]
    assert "Coffee" not in str(error)
    assert sorted(error["candidates"]) == sorted(paths)
    for value in (*error["candidates"], "Harbour Yard Checks", "Port Harbour Checks"):
        assert ask("query_records", {"collection": value})["rows"], value


def test_two_collections_that_a_loose_name_fits_are_both_named_and_neither_is_read(harbour) -> None:
    paths = [collection(harbour, "A", "Harbour Checks", 1), collection(harbour, "B", "Harbour-Checks", 2)]

    error = refusal("query_records", {"collection": "harbour_checks"})

    assert error["code"] == "AMBIGUOUS_COLLECTION"
    assert sorted(error["candidates"]) == sorted(paths)


def test_a_withheld_collection_reads_as_one_that_does_not_exist(harbour) -> None:
    collection(harbour, "Harbour Checks", "Harbour Yard Checks", 1)
    collection(harbour, "Coffee", "Coffee tastings", 2)
    hide(harbour, f"{RECORDS}/Harbour Checks")
    names = ("Harbour Checks", "harbour-yard-checks", "Harbour Yard Check", "Harbour Yard Checks")
    withheld = [refusal("query_records", {"collection": name}) for name in names]
    shutil.rmtree(harbour / RECORDS / "Harbour Checks")

    assert [refusal("query_records", {"collection": name}) for name in names] == withheld
    assert "candidates" not in withheld[0]


def test_a_withheld_collection_is_no_second_reading_of_a_name(harbour) -> None:
    collection(harbour, "A", "Harbour-Checks", 1)
    collection(harbour, "B", "Harbour Checks", 2, slug="seen")
    hide(harbour, f"{RECORDS}/A")

    assert [row["slug"] for row in ask("query_records", {"collection": "harbour_checks"})["rows"]] == ["seen"]


def test_a_plan_answers_to_its_folder_name_and_a_near_title_is_named(harbour) -> None:
    path = "Knowledge Base/Planning/Harbour Works/_collection.md"
    manifest = _planning_manifest()
    title = next(line for line in manifest.splitlines() if line.startswith("title:"))
    plan_memory(harbour, "create", manifest_path=path, why="seed",
                manifest_text=manifest.replace(title, "title: Quay repair programme"))

    assert "read_as" in ask("query_plan_items", {"collection": "harbour-works"})
    error = refusal("query_plan_items", {"collection": "Quay repair"})
    assert error["candidates"] == [path]


def test_a_write_still_takes_an_exact_title_only(harbour) -> None:
    collection(harbour, "Harbour Checks", "Quay inspections", 1)

    error = refusal("add_record", {"collection": "harbour-checks", "why": "log it", "item": {**ledger_item(), "slug": "second"}})

    assert error["code"] == "INVALID_COLLECTION_PATH"
    assert len(record_memory(harbour, "query", collection="Quay inspections")["rows"]) == 1


def test_a_served_store_collection_answers_to_its_folder_name_and_its_near_title(served) -> None:  # noqa: F811
    # One server for all: a store that a server closes answers that it is busy until the next one has opened it.
    by_path, by_folder, near, near_file = ask_each(
        "query_records", *({"collection": name} for name in (X3, "x3", "X3 training", "Meter reading")))

    assert by_path["rows"] and by_folder["rows"] == by_path["rows"]
    assert near["error"].get("candidates") == [X3], near
    assert DATASET in near_file["error"]["candidates"]


def test_a_withheld_store_collection_reads_as_a_name_that_nothing_has(served) -> None:  # noqa: F811
    hide(served, "Records/Health/X3", "Records/dataset")

    near, unknown = ask_each("query_records", {"collection": "X3 training"}, {"collection": "Evening sauna log"})

    assert near["error"]["code"] == "INVALID_COLLECTION_PATH" and near == unknown


# -- Pages --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["harbour-checks-in-spring", "Harbour_Checks in  SPRING"])
def test_a_page_answers_to_its_title_in_another_spelling(harbour, name) -> None:
    page(harbour, "spring", "Harbour checks in spring")

    reply = ask("read_page", {"page": name})

    assert reply["title"] == "Harbour checks in spring", reply
    assert reply["read_as"].startswith("No page has exactly the name")


@pytest.mark.parametrize("name", [
    "Harbour checks in spring", "Harbour checks in spring: what the crew saw",
    f"{NOTES}/Harbour checks in spring", f"{NOTES}/Harbour checks in spring.md",
])
def test_a_shortened_page_title_is_refused_with_the_nearest_and_that_one_reads(harbour, name) -> None:
    page(harbour, "crew", CREW)
    page(harbour, "coffee", "Coffee tastings", 2)

    error = refusal("read_page", {"page": name})

    assert error["code"] == "NOT_FOUND"
    assert f"“{CREW}”" in error["message"] and "Coffee" not in error["message"]
    assert ask("read_page", {"page": CREW})["title"] == CREW


@pytest.mark.parametrize(("held", "other", "same"), [
    ("Freezer at 18", "Freezer at -18", "freezer-at-18"), ("Blood type A", "blood type A-", "blood_type-a")])
def test_a_dash_that_is_no_separator_names_another_page_and_another_collection(harbour, held, other, same) -> None:
    page(harbour, "held", held)
    collection(harbour, "Shelf", held, 1)

    assert refusal("read_page", {"page": other})["code"] == "NOT_FOUND"
    assert refusal("query_records", {"collection": other})["code"] == "INVALID_COLLECTION_PATH"
    assert ask("read_page", {"page": same})["title"] == held
    assert "read_as" in ask("query_records", {"collection": same})


def test_near_pages_that_share_one_title_are_named_by_paths_that_read(harbour) -> None:
    for at, slug in enumerate(("one", "two"), start=1):
        page(harbour, slug, CREW, at)

    told = refusal("read_page", {"page": "Harbour checks in spring"})["message"]

    for slug in ("one", "two"):
        path = f"{NOTES}/{slug}.md"
        assert path in told and ask("read_page", {"page": path})["title"] == CREW


def test_two_pages_that_a_loose_name_fits_are_both_named(harbour) -> None:
    page(harbour, "one", "Harbour checks")
    page(harbour, "two", "Harbour-checks", 2)

    error = refusal("read_page", {"page": "harbour_checks"})

    assert error["code"] == "AMBIGUOUS_REFERENCE"
    assert len(error["candidates"]) == 2


def test_a_path_without_its_ending_reads_the_page_also_when_the_name_has_a_dot(harbour) -> None:
    page(harbour, "Crane v1.2 checks", "Crane load limits")

    assert ask("read_page", {"page": f"{NOTES}/Crane v1.2 checks"})["title"] == "Crane load limits"


@pytest.mark.parametrize("name", ["Knowledge Base/Skills/check-the-quay", "Skills/check-the-quay/", "check-the-quay"])
def test_a_skills_folder_reads_its_skill(harbour, name) -> None:
    rel = harbour / "Knowledge Base/Skills/check-the-quay/SKILL.md"
    rel.parent.mkdir(parents=True)
    rel.write_text("---\nname: check-the-quay\ndescription: Use to check the quay.\n---\n\nLook at the quay.\n")

    assert "Look at the quay." in ask("read_page", {"page": name})["body"]


def test_a_withheld_page_reads_as_one_that_does_not_exist(harbour) -> None:
    secret = page(harbour, "crew", CREW)
    page(harbour, "log", "Harbour checks in autumn", 2)
    hide(harbour, secret)
    names = (CREW, "Harbour checks in spring", "harbour-checks-in-spring:-what-the-crew-found", secret,
             secret.removesuffix(".md"))
    withheld = [refusal("read_page", {"page": name}) for name in names]
    (harbour / secret).unlink()

    assert [refusal("read_page", {"page": name}) for name in names] == withheld
    assert "crew found" not in withheld[1]["message"] and "autumn" in withheld[1]["message"]


def _guest_read(root: Path, name: str) -> dict[str, Any]:
    with request_scope(GUEST):
        try:
            return op_read_memory(root, path=name)
        except OpError as error:
            return error.as_public_dict()
        except ValueError as error:
            return {"message": str(error)}


def test_a_restricted_caller_hears_the_same_for_a_withheld_page_and_for_none(harbour) -> None:
    write_scope(harbour, paths="Notes/Insights/**")
    write_rule(harbour, ceiling=0, audience=GUEST.audience_id)
    secret = page(harbour, "crew", CREW)
    names = (CREW, "Harbour checks in spring", secret)
    withheld = [_guest_read(harbour, name) for name in names]
    assert not [reply for reply in withheld if "body" in reply]
    (harbour / secret).unlink()

    assert [_guest_read(harbour, name) for name in names] == withheld


def test_an_internal_lookup_keeps_its_exact_resolution(harbour) -> None:
    page(harbour, "spring", "Harbour checks in spring")

    assert page_names.resolve_page(harbour, "harbour-checks-in-spring") == "harbour-checks-in-spring"
    before = (harbour / NOTES / "spring.md").read_bytes()
    refusal("edit_note", {"note": "harbour-checks-in-spring", "why": "add", "action": "replace_text",
                          "old_text": "quay", "new_text": "pier"})
    assert (harbour / NOTES / "spring.md").read_bytes() == before


def test_a_failed_lookup_reads_the_held_titles_and_no_page(harbour, monkeypatch) -> None:
    for number in range(1, 40):
        page(harbour, f"page-{number}", f"Quay note {number}", number)
    refusal("read_page", {"page": "No such thing at all"})
    opened: list[str] = []
    read = vault_module.read_guarded_text
    monkeypatch.setattr(vault_module, "read_guarded_text", lambda *args, **kwargs: (opened.append(str(args[1])), read(*args, **kwargs))[1])

    refusal("read_page", {"page": "No such thing at all"})

    assert not [path for path in opened if "page-" in path]


# -- Rows ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scheme", ["evermatter", "exomem"])
def test_a_row_link_reads_the_row(harbour, scheme) -> None:
    collection(harbour, "Harbour Checks", "Quay inspections", 1, slug="quay")
    row = ask("query_records", {"collection": "Quay inspections"})["rows"][0]
    cid = "5e9d1e2f-8f0a-4b6c-9d21-000000000001"

    reply = ask("read_page", {"page": f"{scheme}://record/{cid}/{row['record_id']}"})

    assert reply["row"]["slug"] == "quay", reply
    assert reply["row"]["id"] == row["id"]
    assert reply["collection_id"] == cid and reply["outcome"]


def test_a_row_link_that_names_no_row_gives_the_exact_query_and_a_withheld_one_reads_the_same(harbour) -> None:
    collection(harbour, "Harbour Checks", "Quay inspections", 1)
    row = ask("query_records", {"collection": "Quay inspections"})["rows"][0]
    link = f"evermatter://record/5e9d1e2f-8f0a-4b6c-9d21-000000000001/{row['record_id']}"
    hide(harbour, f"{RECORDS}/Harbour Checks")
    withheld = refusal("read_page", {"page": link})
    (harbour / "Knowledge Base/_access.yaml").unlink()
    shutil.rmtree(harbour / RECORDS / "Harbour Checks")

    assert refusal("read_page", {"page": link}) == withheld
    assert "query_records" in withheld["message"] and "5e9d1e2f-8f0a-4b6c-9d21-000000000001" in withheld["message"]


def test_a_served_row_link_reads_the_row(served) -> None:  # noqa: F811
    def link(replies: list[dict[str, Any]]) -> dict[str, Any]:
        row = replies[0]["rows"][0]
        return {"page": f"evermatter://record/{row['collection_id']}/{row['record_id']}"}

    found, reply = converse(("query_records", lambda _replies: {"collection": X3}), ("read_page", link))

    row = found["rows"][0]
    assert reply["row"]["record_id"] == row["record_id"], reply


# -- Episodes -----------------------------------------------------------------------------------------------------


def test_an_episode_id_reads_its_newest_recap(harbour) -> None:
    episode = "ep-" + "a1" * 16
    saved = ask("save_episode", {"episode": episode, "subject": "Quay repair",
                                 "summary": "The quay crew agreed to start.",
                         "worked_on": ["The quay crew agreed to start."]})
    assert "error" not in saved, saved

    reply = ask("read_page", {"page": episode})

    assert "The quay crew agreed to start." in reply["body"], reply


def test_an_unknown_episode_id_names_the_search(harbour) -> None:
    unknown = refusal("read_page", {"page": "ep-" + "0" * 32})

    assert unknown["code"] == "NOT_FOUND"
    assert "search_memory" in unknown["message"]


def test_a_withheld_recap_reads_as_an_episode_that_does_not_exist(harbour) -> None:
    episode = "ep-" + "a1" * 16
    ask("save_episode", {"episode": episode, "subject": "Quay repair", "summary": "The quay crew agreed to start.",
                         "worked_on": ["The quay crew agreed to start."]})
    recap = ask("read_page", {"page": episode})["path"]
    hide(harbour, recap)

    withheld = refusal("read_page", {"page": episode})

    assert withheld == refusal("read_page", {"page": "ep-" + "0" * 32})

"""scripts/public_page_reads.py on an invented description: nothing new opens by itself, and a review survives."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

PATH = Path(__file__).resolve().parent.parent / "scripts" / "public_page_reads.py"
_spec = importlib.util.spec_from_file_location("public_page_reads_script", PATH)
assert _spec is not None and _spec.loader is not None
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)


def operation(text: str, options: dict[str, dict], example: dict) -> dict:
    parameters = [{"name": name, "in": "query", "schema": {"type": "string"}, **facts} for name, facts in options.items()]
    return {"get": {
        "tags": ["Birdsite"], "summary": text.split(".")[0], "description": text, "parameters": parameters,
        "responses": {"200": {"content": {"application/json": {"example": example}}}},
    }}


LINK = "https://birdsite.example/sam/post/12345"


def description() -> dict:
    comments = [{"id": "c1", "text": "A first comment", "author": "sam", "likes": 3, "reply_token": "r1"},
                {"id": "c2", "text": "A second comment", "author": "kim", "likes": 1, "reply_token": "r2"}]
    return {"paths": {
        "/v1/birdsite/post": operation(
            "Post. Gets one post. Costs 1 credit.", {"url": {"required": True, "example": LINK}},
            {"success": True, "credits_remaining": 9, "title": "A post", "text": "Its words", "url": LINK}),
        "/v1/birdsite/post/comments": operation(
            "Post comments. Gets the comments of a post. Costs 1 credit.",
            {"url": {"required": True, "example": LINK}, "cursor": {"description": "The cursor of the last reply"}},
            {"success": True, "comments": comments, "cursor": "next", "has_more": True}),
    }}


def reviewed() -> dict:
    """The file after a person opened both reads and changed what one shows."""
    document, _ = script.next_file(description(), {})
    for entry in document["entries"].values():
        entry["attributes"]["state"] = "open"
        entry["attributes"].pop("reason")
    document["entries"]["/v1/birdsite/post/comments"]["attributes"]["fields"] = ["text", "likes"]
    return document


def after(change) -> tuple[dict, list[str]]:
    later = copy.deepcopy(description())
    change(later["paths"])
    document, notes = script.next_file(later, reviewed())
    return {name: entry["attributes"] for name, entry in document["entries"].items()}, notes


def test_the_first_file_is_closed_and_says_where_the_list_and_the_next_page_are():
    document, _ = script.next_file(description(), {})
    comments = document["entries"]["/v1/birdsite/post/comments"]["attributes"]

    assert {entry["attributes"]["state"] for entry in document["entries"].values()} == {"closed"}
    assert comments["items"] == ["comments"]
    assert comments["fields"][:2] == ["text", "author"]
    assert comments["next"] == {"take": {"cursor": "cursor"}, "while": "has_more"}
    assert document["sites"]["birdsite"]["hosts"] == ["birdsite.example"]


def test_the_text_of_a_reply_to_an_item_is_a_field_too_when_it_has_another_name():
    later = description()
    example = {"posts": [{"caption": "A post", "likes": 1, "comments": [{"body": "An answer", "likes": 0}]}]}
    later["paths"]["/v1/birdsite/posts"] = operation("Posts. Lists posts.", {}, example)
    document, _ = script.next_file(later, {})
    posts = document["entries"]["/v1/birdsite/posts"]["attributes"]

    assert posts["replies"] == "comments"
    assert posts["fields"][:2] == ["caption", "body"]


def test_a_link_in_a_reply_fills_the_option_of_the_reads_that_take_such_a_link():
    document, _ = script.next_file(description(), {})

    assert document["entries"]["/v1/birdsite/post"]["attributes"]["gives"]["url"] == {
        "option": "url", "reads": ["/v1/birdsite/post/comments"]}


@pytest.mark.parametrize(("name", "text"), [
    ("/v1/birdsite/profile", "Profile. Gets a profile. Costs 1 credit."),
    ("/v1/account/balance", "Balance. Gets the balance of your account."),
    ("/v1/birdsite/audience", "Audience. Gets the audience. Costs 26 credits."),
])
def test_a_new_read_comes_out_closed(name, text):
    attributes, notes = after(lambda paths: paths.update({name: operation(text, {}, {"title": "x"})}))

    assert attributes[name]["state"] == "closed"
    assert attributes["/v1/birdsite/post"]["state"] == "open"
    assert any(name in note for note in notes)


def test_a_changed_price_closes_an_open_read():
    def dearer(paths):
        paths["/v1/birdsite/post"]["get"]["description"] = "Post. Gets one post. Costs 5 credits."

    attributes, notes = after(dearer)

    assert attributes["/v1/birdsite/post"]["state"] == "closed"
    assert attributes["/v1/birdsite/post"]["price"] == 5
    assert attributes["/v1/birdsite/post/comments"]["state"] == "open"
    assert any("/v1/birdsite/post" in note and "price" in note for note in notes)


@pytest.mark.parametrize(("field", "earlier", "later"), [
    ("summary", "One credit.", "Costs thirteen credits."),
    ("description", "Costs 1 credit per 100 results.", "Costs 1 credit per 10 results."),
    ("option", "Returns the post.", "Returns the post. Costs 1 extra credit."),
    ("option", "Costs 1 credit per 100 results.", "Costs 1 credit per 10 results."),
])
def test_price_digests_close_unreviewed_changes_in_every_input(field, earlier, later):
    """Price prose once vanished from the proposal when its number or unit escaped the recognizer."""
    first = description()
    name = "/v1/birdsite/post"
    operation = first["paths"][name]["get"]
    target = operation["parameters"][0] if field == "option" else operation
    member = "description" if field == "option" else field
    target[member] = earlier
    before, _ = script.next_file(first, {})
    old = before["entries"][name]["attributes"]
    old["state"] = "open"
    old.pop("reason")
    old["options"]["url"].pop("closed", None)
    target[member] = later

    updated, notes = script.next_file(first, before)

    new = updated["entries"][name]["attributes"]
    if field == "option":
        assert new["state"] == "open" and new["options"]["url"].get("closed") == script.PRICE_CHANGED
    else:
        assert new["state"] == "closed" and new.get("reason") == script.PRICE_CHANGED
    assert new["price_inputs"] != old["price_inputs"]
    assert any("price input changed" in note for note in notes)


def test_a_change_of_what_a_reply_looks_like_leaves_the_read_open():
    def described(paths):
        paths["/v1/birdsite/post/comments"]["get"].setdefault("responses", {})["200"] = {"description": "A list of comments"}

    updated, notes = after(described)
    assert updated["/v1/birdsite/post/comments"]["state"] == "open"
    assert not any("price input changed" in note for note in notes)


def test_an_option_default_change_closes_the_read_too():
    """Omitting an option can change the charge when the supplier changes that option's default."""
    def new_default(paths):
        cursor = paths["/v1/birdsite/post/comments"]["get"]["parameters"][1]
        cursor["schema"]["default"] = "all"

    updated, notes = after(new_default)
    assert updated["/v1/birdsite/post/comments"]["state"] == "closed"
    assert any("price input changed" in note for note in notes)


@pytest.mark.parametrize("text", [
    "Adds the replies. Costs 15 credits.", "Transcribes the sound at 10 credits per started minute.",
    "Reads more, one credit for each comment.",
])
def test_a_price_in_an_option_closes_the_option_and_not_the_read(text):
    def priced(paths):
        paths["/v1/birdsite/post"]["get"]["parameters"][0]["description"] = text

    attributes, _ = after(priced)

    assert attributes["/v1/birdsite/post"]["options"]["url"]["closed"]
    assert attributes["/v1/birdsite/post"]["state"] == "open"


def test_a_closed_option_keeps_its_reason_when_its_text_changes():
    before, name = reviewed(), "/v1/birdsite/post/comments"
    before["entries"][name]["attributes"]["options"]["cursor"]["closed"] = "it leaves out values"
    later = description()
    for text in ("Another cursor", "A third cursor"):
        later["paths"][name]["get"]["parameters"][1]["description"] = text
        before, _ = script.next_file(later, before)
        option = before["entries"][name]["attributes"]["options"]["cursor"]
        assert option["closed"] == f"it leaves out values; {script.PRICE_CHANGED}"


def test_a_new_option_of_a_reviewed_read_comes_out_closed():
    def longer(paths):
        paths["/v1/birdsite/post"]["get"]["parameters"].append({"name": "deep", "in": "query", "schema": {"type": "boolean"}})

    attributes, _ = after(longer)

    assert attributes["/v1/birdsite/post"]["options"]["deep"]["closed"]
    assert "closed" not in attributes["/v1/birdsite/post"]["options"]["url"]


def test_a_price_in_an_option_of_a_new_read_closes_the_option():
    read = operation("Clip. Gets a clip. Costs 1 credit.", {"full": {"description": "The whole clip, 10 credits."}}, {"title": "x"})
    attributes, _ = after(lambda paths: paths.update({"/v1/birdsite/clip": read}))

    assert attributes["/v1/birdsite/clip"]["options"]["full"]["closed"]


def test_an_unchanged_description_keeps_every_reviewed_value():
    before = reviewed()

    document, notes = script.next_file(description(), before)

    assert document == before
    assert notes == []


def test_an_example_link_of_the_supplier_is_left_out_because_it_can_name_a_person():
    later = description()
    later["paths"]["/v1/birdsite/post"]["get"]["parameters"][0]["description"] = f"The link of the post, e.g. {LINK}."
    document, _ = script.next_file(later, {})

    assert document["entries"]["/v1/birdsite/post"]["attributes"]["options"]["url"]["text"] == "The link of the post"


def test_what_is_the_suppliers_own_is_in_no_text_and_no_option():
    later = description()
    read = later["paths"]["/v1/birdsite/post"]["get"]
    read["description"] = "Scrapes one post. Ask ScrapeCreators for more. Kept in the cache for a day. Costs 1 credit. Uses paid AI only without captions."
    read["parameters"].append({"name": "cache_max_age", "in": "query", "schema": {"type": "string"}})
    read["tags"], read["summary"] = ["Scrape Creators"], "Post"
    document, _ = script.next_file(later, {})
    entry = document["entries"]["/v1/birdsite/post"]

    assert entry["label"] == "Account: Post"
    assert entry["description"] == "Reads one post. Uses AI only without captions."
    assert list(entry["attributes"]["options"]) == ["url"]


def test_a_pack_alias_is_used_and_an_unknown_reply_field_reaches_the_proposal():
    """A new field spelling and a supplier spelling added to the pack previously had no path into generation."""
    name = "/v1/birdsite/post/comments"
    later = description()
    operation = later["paths"][name]["get"]
    operation["summary"] = "Comments from Vendor Example"
    example = script.example_reply(operation)
    example["comments"][0] = {"blurb": "The rain fell.", "mystery": "This value must stay out of the proposal"}
    _, unknown = script.next_file(later, {})
    assert any("comments.blurb" in note for note in unknown)
    generator = yaml.safe_load(script.PACK.read_text(encoding="utf-8")).get("generator", {})
    pack = {"supplier": ["vendor example"], "generator": generator}
    generator.setdefault("fields", {})["text"] = r"^(text|blurb)$"

    proposed, notes = script.next_file(later, pack)

    entry = proposed["entries"][name]
    assert "blurb" in entry["attributes"]["fields"]
    assert "Vendor Example" not in entry["label"]
    assert any("comments.mystery" in note for note in notes)
    assert all("This value" not in note for note in notes)

    example["comments"][0]["unmapped"] = example["comments"][0].pop("mystery")
    updated, notes = script.next_file(later, proposed)
    assert updated["entries"][name]["attributes"]["example_fields"] != entry["attributes"]["example_fields"]
    assert any("comments.unmapped" in note for note in notes)


def test_a_required_option_that_no_reply_fills_is_listed():
    later = description()
    later["paths"]["/v1/birdsite/search"] = operation("Search. Finds posts.", {"query": {"required": True}}, {"posts": []})
    document, _ = script.next_file(later, {})

    missing = script.without_source(document)

    assert missing["query"] == ["/v1/birdsite/search"]
    assert "/v1/birdsite/post/comments" not in missing.get("url", [])


def test_the_command_writes_the_file_and_the_text_for_the_pull_request(tmp_path, monkeypatch, capsys):
    source, pack, summary = tmp_path / "description.json", tmp_path / "pack.yaml", tmp_path / "summary.md"
    source.write_text(json.dumps(description()), encoding="utf-8")
    pack.write_text(script.dump(reviewed()), encoding="utf-8")
    before = pack.read_bytes()
    monkeypatch.setattr(sys, "argv", ["public_page_reads.py", str(source), "--file", str(pack), "--summary", str(summary)])

    script.main()

    assert pack.read_bytes() == before
    assert summary.read_text(encoding="utf-8") == capsys.readouterr().out.removesuffix("\n")
    assert yaml.safe_load(before)["entries"]["/v1/birdsite/post"]["attributes"]["state"] == "open"

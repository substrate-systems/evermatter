"""Every read operation that the registry publishes leaves a replaced Source out, or says here why it does not.

`test_replaced_source_serves_nothing` asks the replies that somebody thought of. This module asks the registry, so it
asks a new read operation too. The test fails when that reply names the page, and when the read only refuses the
arguments that are here.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from _vault_backend import backend_writer, prepare_vault
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from dreamer_fixture import warm_identity
from test_replaced_source_serves_nothing import (
    EPISODE,
    FORGOTTEN,
    KEPT,
    SLUG,
    Saved,
    _publish,
    _recap,
    _replace,
    _save,
    _warm,
)
from test_replaced_source_serves_nothing import owner as owner

from evermatter import commands, epistemic_graph, memory_refs, operation_entries

#: A Source with every form of words that a reader looks for: a title, a line with its origin, a fact, and a relation
#: whose label no registry knows.
SOURCE = f"""Dinner that week was {KEPT}. Odile got into the county {FORGOTTEN}. <!-- conv:2026-06-01 -->

See [[Odile]].

## Observations

- [fact] Odile sings in the {FORGOTTEN}.

## Relations

- sings_beside [[Odile]]
"""

#: The reads that still name the page, by the reason. The specification lists them: the stored file is there until
#: its content is removed for good, and these show the stored files or what another page stores.
NAMES_THE_PAGE = {
    "a list of stored files": {
        "browse_memory:overview", "browse_memory:folder-list", "manage_memory_file:files", "adopt_vault:scan-only",
        "process_media:status", "maintain_memory:rollback-identity",
    },
    "a write preview resolves the links that the note itself stores": {"manage_memory_file:validate-append"},
}
#: The reads that only refuse in this vault, by the reason.
CANNOT_ANSWER_HERE = {
    "the review item went with the page": {"review_memory:item", "review_item_context:item-context"},
    "it takes the ref or the key of something that this vault has not": {
        "adoption_studio:work-item", "review_memory:write-advisory-result", "episode_memory:material",
        "maintain_memory:curation-status", "manage_packs:preview", "transfer_artifact:cancel", "schema_memory:preview-binding",
    },
    "this vault holds no collection, and a record shows a link as it is stored": {
        "plan_memory:history", "plan_memory:query", "plan_memory:validate", "record_memory:history", "record_memory:import",
        "record_memory:inspect", "record_memory:query", "record_memory:validate", "maintain_memory:structured-files",
        "maintain_memory:collections-store-adopt-local",
    },
    "it reads a file that is no page, or hands one over as a page read does": {
        "query_dataset:dataset", "read_media:audio", "read_media:image", "read_media:preview", "read_media:video",
        "transfer_artifact:download", "observe_transfer", "maintain_memory:convert-originals",
    },
    "it asks a public site, which no test reaches; test_video_research.py checks the saved Source that its reply names": {
        "search_public_transcripts:find",
    },
    "it asks a public site and reads no page of the vault": {"read_public_page:read"},
    "it needs the owner's authority from the dispatcher, and says who may read": {
        "govern_memory:explain", "govern_memory:list", "govern_memory:simulate", "govern_memory:vocabulary-request",
        "govern_memory:vocabulary-status",
    },
    "it is the preview of one write to a page that the caller names, or an exact read of one unit": {
        "manage_memory_file:validate-classify", "manage_memory_file:validate-create", "manage_memory_file:validate-move",
        "maintain_memory:curation-preview", "maintain_memory:curation-work-item", "observe_memory:observation",
        "observe_memory:validate-assess", "observe_memory:validate-embed", "observe_memory:validate-move",
        "observe_memory:validate-remove", "observe_memory:validate-supersede",
    },
}
#: Reads that named the page before it was replaced. Without them the silence afterwards would prove little.
CONTROL = {
    "review_memory:relation-queue", "review_memory:provenance", "review_memory:item", "review_item_context:item-context",
    "connect_memory:suggest-relations", "connect_memory:resolve-relation", "schema_memory:propose-relation",
}

#: A read that answers only to words of its own.
OWN_ARGUMENTS: dict[str, dict[str, object]] = {
    "record_memory:inspect": {"collection": "none"},
    "schema_memory:propose-relation": {"proposal": {
        "requested_label": "sings_beside", "parent": "links_to", "description": "Sings beside.", "direction": "directed",
    }},
}


def _operations(by_reason: dict[str, set[str]]) -> set[str]:
    return set().union(*by_reason.values())


def _review_item(vault: Path, page: str) -> str:
    items = commands.op_attention(vault, categories=["unprocessed_source"], limit=50)["items"]
    return next(item["ref"] for item in items if item["path"] == page)


def _values(page: str, ref: str) -> dict[str, object]:
    """A value for each argument that a read can need. `_reads` gives the path: the page, a note that cites it, its folder."""
    return {
        "query": "Odile dinner", "target": "Odile", "name": "Odile", "draft_title": "Odile", "draft_body": "Odile and dinner",
        "sources": [page], "paths": [page], "ref": ref, "unit_ref": f"{ref}#fact", "requested_relation": "sings_beside",
        "episode": EPISODE, "proposal": {}, "uploads": ["none"], "url": "https://example.org/a",
        "system": "chatgpt", "status": {"transfers": []},
    }


def _reads(page: str, note: str, ref: str, review: str) -> Iterator[tuple[str, object, dict[str, object]]]:
    """Each read operation with its required arguments, and again with each group of arguments that widens it."""
    values = _values(page, ref)
    for command in commands.PRODUCT_COMMANDS:
        operations = operation_entries.OPERATIONS.get(command.name)
        if operations is None:
            if command.read_only:
                yield command.name, command, {p.name: values[p.name] for p in command.params if p.name in values}
            continue
        for entry in operations.entries:
            if entry.effect != "read":
                continue
            rendering = next(item for item in command.renderings if item.name == entry.rendering)
            chosen = dict(rendering.arguments_for(entry))
            name = f"{command.name}:{entry.kind}"
            needed = {field: values.get(field, "none") for field in entry.required if field not in chosen}
            needed.update(OWN_ARGUMENTS.get(name, {}))
            if "ref" in needed and command.name.startswith("review_"):
                needed["ref"] = review
            for widened in (
                (), ("query",), ("path",), ("target",), ("requested_relation",), ("paths",), ("episode",),
                ("draft_title", "draft_body"), ("path", "requested_relation"),
            ):
                if not set(widened) <= entry.fields:
                    continue
                for path in (page, note, page.rpartition("/")[0]) if "path" in {*needed, *widened} else (None,):
                    given = {**needed, **{field: values[field] for field in widened if field != "path"}, **chosen}
                    if path is not None:
                        given["path"] = path
                    yield name, command, given


def _note(vault: Path, slug: str, *, cites: str = "", body: str, folder: str = "Notes/Insights", kind: str = "insight") -> str:
    rel = f"Knowledge Base/{folder}/{slug}.md"
    sources = f'sources:\n  - "[[{cites}]]"\n' if cites else ""
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).write_text(
        f"---\ntitle: {slug}\nexomem_id: {uuid.uuid5(uuid.NAMESPACE_URL, slug)}\ntype: {kind}\nstatus: active\n"
        f"created: 2026-06-02\nupdated: 2026-06-02\n{sources}---\n\n# {slug}\n\n{body}\n", encoding="utf-8",
    )
    return rel


def _ask(vault: Path, schema, page: str, note: str, ref: str, review: str) -> tuple[dict[str, str], dict[str, str]]:
    """The reads whose reply names the page, each with the words around the name, and the reads that only refused."""
    named: dict[str, str] = {}
    refused: dict[str, str] = {}
    answered: set[str] = set()
    link = page.removesuffix(".md")
    for name, command, arguments in _reads(page, note, ref, review):
        try:
            reply = command.leaf(vault, *([schema] if command.needs_schema else []), **arguments)
            text = json.dumps(reply, default=str, ensure_ascii=False)
            answered.add(name)
        except Exception as refusal:  # noqa: BLE001 - a refusal is a reply too, and it can quote the page
            text = refused[name] = str(refusal)
        # A note keeps its own link to the page, and a reply may repeat the path that the caller typed.
        for own in (f"[[{link}]]", f'"sources": ["{link}"]', link if page in json.dumps(arguments) else ""):
            text = text.replace(own, "") if own else text
        text = text.lower()
        at = max(text.find(FORGOTTEN), text.find(SLUG))
        if at >= 0:
            named.setdefault(name, f"{arguments} -> {text[max(0, at - 120):at + 40]}")
    return named, {name: text for name, text in refused.items() if name not in answered}


@pytest.mark.timeout(600)  # it asks every read of the product, some of them several times
def test_every_read_operation_leaves_a_replaced_source_out(vault, source_schema, vault_backend, monkeypatch):
    """Catches a read operation, old or new, that reads the pages itself and does not ask which of them still speaks."""
    recap = _recap(vault, source_schema, subject=f"Odile joins the {FORGOTTEN}", summary=f"Odile and the {FORGOTTEN}",
                   decided=f"Odile sings in the {FORGOTTEN}")
    recap = Saved(recap, (vault / recap).read_text(encoding="utf-8"))
    old = _save(vault, source_schema, title=f"Odile joins the {FORGOTTEN}", content=SOURCE)
    link = old.path.removesuffix(".md")
    note = _note(vault, "week-plan", cites=link, body=f"Cook after [[{link}]] this week.")
    _note(vault, "shopping", cites=link, body="Buy bones and carrots for Odile.")
    _note(vault, "Odile", body="Odile cooks on Sundays.", folder="Entities/People", kind="entity\nentity_type: person")
    _note(vault, "table", body=f"Lay for two, see [[{link}]].")
    ref = memory_refs.memory_ref(memory_refs.identity_from_markdown(old.text))

    def publish() -> None:
        _warm(vault)
        _publish(vault)
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
        warm_identity(vault, monkeypatch)  # without it the relation queue answers only that it is warming

    publish()
    review = _review_item(vault, old.path)
    if vault_backend == "file":
        named, _refused = _ask(vault, source_schema, old.path, note, ref, review)
        assert CONTROL <= named.keys(), "control: these name the page while it speaks"

    for page in (old, recap):
        _replace(vault, source_schema, page)
    publish()
    prepare_vault(vault)
    with backend_writer(vault):
        named, refused = _ask(vault, source_schema, old.path, note, ref, review)
    assert all((vault / page.path).read_text(encoding="utf-8") == page.text for page in (old, recap))
    expected = _operations(NAMES_THE_PAGE)
    assert {name: where for name, where in named.items() if name not in expected} == {}
    silent = _operations(CANNOT_ANSWER_HERE)
    assert {name: text for name, text in refused.items() if name not in silent} == {}, "give this read its arguments"
    if vault_backend == "file":  # a store answers some reads that a file vault refuses, so only one of them can be exact
        assert named.keys() == expected and refused.keys() == silent, "a line above is no longer true"

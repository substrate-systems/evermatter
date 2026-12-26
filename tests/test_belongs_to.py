"""A direct save names the pages it belongs to without editing them."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import initialize_vault_state_offline
from fastmcp import Client
from test_client_artifacts import _staged
from test_connector_boundary import configured_boundary  # noqa: F401
from test_root_store import stored_root  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external

from evermatter import (
    client_artifacts,
    commands,
    duplicates,
    freshness,
    memory_refs,
    page_names,
    preserve,
    schema,
    server,
    state_migration,
    temporal,
    writer_lease,
)
from evermatter import vault as pages
from evermatter.governance.principal import library_scope, request_scope

SURVEY = "Harbour Survey"
FIRST = "Rhea Vale"
SECOND = "Ivo Reed"
MEMORY_ID = "00000000-0000-4000-8000-0000000000c1"
ARTIFACTS = {
    "quay.png": ("image/png", b"\x89PNG\r\n\x1a\nquay"),
    "chart.pdf": ("application/pdf", b"%PDF-1.4\nQuay"),
    "calls.wav": ("audio/wav", b"RIFF\x10\0\0\0WAVEcalls"),
    "log.md": ("text/markdown", b"# Survey log\n\nThe tide was low."),
}


def note(root: Path, slug: str, title: str, **fields) -> str:
    rel = pages.kb_root(root).relative_to(root) / "Notes" / "Insights" / f"{slug}.md"
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    metadata = {"type": "insight", "title": title, **fields}
    text = "---\n" + "".join(f"{key}: {json.dumps(value)}\n" for key, value in metadata.items()) + "---\n\nProof.\n"
    pages.batch_atomic_write([pages.PlannedWrite(path=path, content=text)], vault_root=root)
    return rel.as_posix()


def handle(name: str) -> dict:
    return {"download_url": f"https://files.example/{name}", "file_id": name, "file_name": name}


def payload(tool: str, names: tuple[str, ...] = (), *, caption: str = "Quay notes") -> dict:
    values = ({"title": caption, "source_kind": "session"} if tool == "save_source"
              else {"scope": "quay", "category": "raw", "title": caption})
    if names:
        return {**values, "files": [handle(name) for name in names]}
    if tool == "save_source":
        return {**values, "content": f"{caption}. Two boats tied up."}
    return {**values, "text": f"{caption}. Two boats tied up.", "name": "berths.txt"}


@pytest.fixture
def stage_files(tmp_path, monkeypatch):
    def stage(file, _budget, **_kwargs):
        name = file["file_name"]
        mime, data = ARTIFACTS[name]
        return replace(_staged(tmp_path, file["file_id"], name, data), content_type=mime)

    monkeypatch.setattr(client_artifacts, "stage_artifact", stage)


def send(root: Path, monkeypatch, tool: str, **arguments) -> dict:
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)

    async def call():
        async with Client(server.build_server(require_auth=False)) as client:
            result = await client.call_tool(tool, arguments, raise_on_error=False)
            return result.structured_content or json.loads(result.content[0].text)

    return asyncio.run(call())


def file_pages(reply: dict) -> list[str]:
    return [row.get("sidecar_path") or row["page"] for row in reply["files"]]


@pytest.mark.parametrize("tool", ["save_source", "save_evidence"])
@pytest.mark.parametrize("name", [*ARTIFACTS, None], ids=[*ARTIFACTS, "text"])
def test_each_tool_keeps_the_file_and_its_link(vault, monkeypatch, stage_files, tool, name):
    person = note(vault, "rhea", FIRST)
    before = (vault / person).read_bytes()

    reply = send(vault, monkeypatch, tool, **payload(tool, (name,) if name else ()), belongs_to=[FIRST])

    assert reply.get("linked_to") == [FIRST], reply
    with library_scope():
        inbound = commands.op_list_inbound_links(vault, person)
    [saved] = [row["path"] for row in inbound["inbound"]]
    assert pages.parse_frontmatter((vault / saved).read_text())[0]["belongs_to"] == [f"[[{person[:-3]}]]"]
    assert (vault / person).read_bytes() == before
    if tool == "save_evidence" and name == "log.md":
        assert saved == file_pages(reply)[0] and saved != reply["files"][0]["stored_path"]


@pytest.mark.parametrize("tool", ["save_source", "save_evidence"])
def test_two_files_share_three_links_and_two_names_for_one_page_count_once(vault, monkeypatch, stage_files, tool):
    targets = [
        note(vault, "rhea", FIRST, exomem_id=MEMORY_ID),
        note(vault, "ivo", SECOND),
        note(vault, "survey", SURVEY),
    ]
    before = [(vault / target).read_bytes() for target in targets]

    reply = send(vault, monkeypatch, tool, **payload(tool, ("chart.pdf", "log.md")),
                 belongs_to=[FIRST, memory_refs.memory_ref(MEMORY_ID), SECOND, SURVEY])

    assert reply.get("linked_to") == [FIRST, SECOND, SURVEY], reply
    saved = set(file_pages(reply))
    assert len(saved) == 2
    with library_scope():
        for target in targets:
            assert {row["path"] for row in commands.op_list_inbound_links(vault, target)["inbound"]} == saved
    for path in saved:
        assert pages.parse_frontmatter((vault / path).read_text())[0]["belongs_to"] == [
            f"[[{target[:-3]}]]" for target in targets
        ]
    assert [(vault / target).read_bytes() for target in targets] == before


@pytest.mark.parametrize("root_fixture", ["vault", "stored_root"], ids=["file-mode", "store-mode"])
def test_saved_page_shows_from_both_pages_before_derivation(request, root_fixture):
    root = request.getfixturevalue(root_fixture)
    person = note(root, "rhea", FIRST)
    # Keep the store fixture on this thread, where its writer is bound.
    with library_scope():
        kept = commands.op_preserve_evidence(root, scope="quay", category="raw", filename="log.md",
                                            content="The tide was low.", belongs_to=[FIRST])
        assert kept.get("linked_to") == [FIRST]
        saved = kept["sidecar_path"]
        inbound = commands.op_list_inbound_links(root, person)
        assert [row["path"] for row in inbound["inbound"]] == [saved]
        read = commands.op_read_memory(root, path=person, links=True)
        assert [row["path"] for row in read["links"]["inbound"]] == [saved]
        read = commands.op_read_memory(root, path=saved, frontmatter_only=True)
        assert read["frontmatter"]["belongs_to"] == [f"[[{person[:-3]}]]"]


@pytest.mark.parametrize("value", [["x"] * 9, [1], "Quay"])
def test_the_tool_refuses_an_invalid_list(vault, monkeypatch, value):
    reply = send(vault, monkeypatch, "save_source", **payload("save_source"), belongs_to=value)
    assert "belongs_to" in json.dumps(reply)
    assert "linked_to" not in reply
    assert not list((pages.kb_root(vault) / "Sources").rglob("*quay-notes*.md"))


def test_exact_names_only(vault, monkeypatch):
    target = note(vault, "rhea", FIRST, aliases=["The pilot"], exomem_id=MEMORY_ID)
    note(vault, "former-rhea", FIRST, status="archived")
    archive = pages.kb_root(vault) / "Sources" / "Articles" / "namesake.md"
    archive.write_text(f"---\ntitle: {FIRST}\ntype: source\n---\n\nOriginal.\n")
    evidence = pages.kb_root(vault) / "Evidence" / "namesake.md"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(f"---\ntitle: {FIRST}\ntype: evidence\n---\n\nOriginal.\n")
    with library_scope():
        short_id = page_names.read_identity(vault, target).id
    reply = send(vault, monkeypatch, "save_source", **payload("save_source"),
                 belongs_to=["Rhea", "Rhea Gale", "The pilot", f"[[{FIRST.lower()}]]",
                             target[:-3], f"[[{target[:-3]}]]", short_id, MEMORY_ID])
    assert reply.get("linked_to") == [FIRST], reply
    assert len(reply["not_linked"]) == 3
    (vault / target).unlink()
    (vault / target).with_name("former-rhea.md").unlink()
    values = [FIRST, archive.relative_to(vault).as_posix(), evidence.relative_to(vault).as_posix()]
    reply = send(vault, monkeypatch, "save_source", **payload("save_source", caption="New chart"), belongs_to=values)
    assert "linked_to" not in reply
    assert len(reply["not_linked"]) == len(values)
    assert len({sentence.replace(value, "<name>") for sentence, value in zip(reply["not_linked"], values)}) == 1


@pytest.mark.parametrize("problem", [page_names.PageTitlesWarming, page_names.PageLookupDeadline, RuntimeError])
def test_a_lookup_failure_keeps_the_file(vault, monkeypatch, problem):
    def unavailable(*_args, **_kwargs):
        raise problem()

    monkeypatch.setattr(page_names, "resolve_page", unavailable)

    reply = send(vault, monkeypatch, "save_evidence", **payload("save_evidence"), belongs_to=[FIRST])

    assert "could not be checked" in reply["not_linked"][0]
    assert "linked_to" not in reply


def test_mixed_names_have_distinct_answers(vault, monkeypatch):
    note(vault, "rhea", FIRST)
    note(vault, "ivo", SECOND)
    first = note(vault, "west", "Quay Foreman")
    second = note(vault, "east", "Quay Foreman")
    delimiter = note(vault, "bay#four", "Bay Four")
    reply = send(vault, monkeypatch, "save_source", **payload("save_source"),
                 belongs_to=[FIRST, "Aro Wren", SECOND, "Quay Foreman", delimiter])

    assert reply.get("linked_to") == [FIRST, SECOND], reply
    absent, ambiguous, unlinkable = reply["not_linked"]
    assert absent.replace("Aro Wren", delimiter) == unlinkable
    assert "[[" in absent and "Aro Wren" in absent
    with library_scope():
        for path in [first, second]:
            assert page_names.read_identity(vault, path).id in ambiguous


@pytest.fixture
def restricted_writer(vault, configured_boundary):  # noqa: F811
    config, authenticate = configured_boundary
    data = json.loads(config.read_text())
    data["capture_paths"].append("Knowledge Base/Evidence/Workspace/Files")
    config.write_text(json.dumps(data))
    inbox = pages.kb_root(vault) / "_Governance/scopes/inbox.yaml"
    inbox.write_text(inbox.read_text().replace('["Capture/**"]', '["Capture/**", "Evidence/Workspace/Files/**"]'))
    authority = state_migration.assert_offline_migration_authority(source="isolated file links fixture")
    state_migration.arm_connector_boundary_offline(vault, authority=authority)
    return authenticate("limited")


def test_a_restricted_caller_cannot_confirm_a_hidden_name(vault, monkeypatch, restricted_writer):
    with library_scope():
        hidden = note(vault, "rhea", FIRST, exomem_id=MEMORY_ID, projects=["private-project"])
        note(vault, "ivo", SECOND)
    values = [FIRST, hidden, memory_refs.memory_ref(MEMORY_ID)]
    monkeypatch.setattr(memory_refs, "new_id", lambda: "00000000-0000-4000-8000-0000000000c2")
    monkeypatch.setattr(temporal, "now", lambda: dt.datetime(2026, 12, 1, tzinfo=dt.UTC))

    # The duplicate index can warm between calls. Use the same empty index answer in both.
    monkeypatch.setattr(duplicates, "find_duplicate", lambda *_args, **_kwargs: duplicates.DuplicateLookup())

    def keep():
        with request_scope(restricted_writer):
            return commands.op_preserve_evidence(vault, scope="Workspace", category="Files", filename="day.txt",
                                                 content="First reading", belongs_to=[*values, SECOND])

    kept = keep()
    (vault / hidden).unlink()
    (vault / kept["path"]).unlink()
    (vault / kept["sidecar_path"]).unlink()

    assert kept["linked_to"] == [SECOND]
    assert len(kept["not_linked"]) == len(values)
    assert keep() == kept


def test_a_hidden_namesake_does_not_make_a_visible_title_ambiguous(vault, restricted_writer):
    with library_scope():
        note(vault, "private-rhea", FIRST, projects=["private-project"])
        visible = note(vault, "public-rhea", FIRST)

    with request_scope(restricted_writer):
        reply = commands.op_preserve_evidence(vault, scope="Workspace", category="Files", filename="day.txt",
                                              content="First reading", belongs_to=[FIRST])

    assert reply.get("linked_to") == [FIRST], reply
    assert "not_linked" not in reply
    fields = pages.parse_frontmatter((vault / reply["sidecar_path"]).read_text())[0]
    assert fields["belongs_to"] == [f"[[{visible[:-3]}]]"]


@pytest.mark.parametrize("tool", ["save_source", "save_evidence"])
@pytest.mark.parametrize("extra", [{}, {"belongs_to": []}], ids=["omitted", "empty"])
def test_a_save_without_links_matches_the_reply_and_page_from_before_the_change(vault, monkeypatch, tool, extra):
    baseline = json.loads((Path(__file__).parent / "fixtures" / "belongs_to_before_slice.json").read_text())[tool]
    monkeypatch.setattr(temporal, "now", lambda: dt.datetime(2026, 12, 1, tzinfo=dt.UTC))
    monkeypatch.setattr(memory_refs, "new_id", lambda: "00000000-0000-4000-8000-0000000000c3")
    monkeypatch.setattr(duplicates, "find_duplicate",
                        lambda *_args, **_kwargs: duplicates.DuplicateLookup(available=False))
    args = payload(tool)
    if tool == "save_source":
        name = "capture_source"
        injected = (schema.load_source_schema(vault),)
    else:
        name = "preserve_evidence"
        injected = ()
        args.update(filename=args.pop("name"), content=args.pop("text"))
    command = next(item for item in commands.product_commands_for("mcp") if item.name == name)
    with library_scope():
        reply = writer_lease.invoke_command(command, vault, *injected, response_detail="compact", **args, **extra)

    assert reply == baseline["reply"]
    saved = reply["path"] if tool == "save_source" else reply["path"] + ".md"
    assert (vault / saved).read_bytes() == baseline["page"].encode()


@pytest.mark.parametrize(
    ("tool", "arguments", "route"),
    [
        ("save_source", {"title": "Chart", "url": "https://files.example/chart.pdf"}, "link fetches"),
        ("save_source", {"title": "Chart", "upload": {"path": "/chart.pdf"}}, "uploads"),
        ("save_evidence", {"scope": "quay", "category": "raw", "upload": {"path": "/chart.pdf"}}, "uploads"),
        ("save_source", {"title": "Chart", "options": {"correction": {"source": "Old chart"}}}, "corrections"),
        ("save_source", {"title": "Chart", "options": {"adoption": {}}}, "adoption"),
        ("save_evidence", {"scope": "quay", "category": "raw", "files": [handle("chart.pdf")],
                           "options": {"adoption": {}}}, "adoption"),
        ("save_evidence", {"scope": "quay", "category": "raw", "files": [handle("chart.pdf")],
                           "options": {"archive": "members"}}, "archive members"),
    ],
)
def test_a_deferred_route_names_the_unsupported_field(vault, monkeypatch, tool, arguments, route):
    reply = send(vault, monkeypatch, tool, **arguments, belongs_to=[FIRST])
    assert f"belongs_to is not supported yet for {route}." in json.dumps(reply)


@pytest.mark.parametrize("tool", ["save_source", "save_evidence"])
@pytest.mark.usefixtures("duplicate_index")
def test_a_repeat_in_a_batch_refuses_the_link_without_stopping_a_new_save(vault, monkeypatch, tool, stage_files):
    note(vault, "rhea", FIRST)
    original = send(vault, monkeypatch, tool, **payload(tool, ("chart.pdf",)))
    [earlier] = file_pages(original)
    before = (vault / earlier).read_bytes()

    reply = send(vault, monkeypatch, tool, **payload(tool, ("chart.pdf", "log.md")), belongs_to=[FIRST])

    assert reply.get("linked_to") == [FIRST], reply
    repeated = next(row for row in reply["files"] if row["file_id"] == "chart.pdf")
    assert repeated["outcome"] == "failed"
    assert "belongs_to is not supported yet for repeat saves." in json.dumps(repeated)
    assert (vault / earlier).read_bytes() == before


def test_withheld_links_read_as_missing_and_a_withheld_file_reads_as_absent(vault, tmp_path):
    hidden = note(vault, "rhea", FIRST, exomem_id=MEMORY_ID, tags=["secret"])
    visible = note(vault, "ivo", SECOND)
    restrict_external(vault, 'tags: ["secret"]')
    with library_scope():
        public_file = commands.op_preserve_evidence(vault, scope="quay", category="raw", filename="day.txt",
                                                    content="Two boats", belongs_to=[FIRST, SECOND])["sidecar_path"]
        private_file = commands.op_preserve_evidence(vault, scope="quay", category="raw", filename="night.txt",
                                                     content="Three boats", belongs_to=[SECOND])["sidecar_path"]
    hidden_file = vault / private_file
    hidden_file.write_text(preserve._set_frontmatter_field(hidden_file.read_text(), "tags", "[secret]"))

    def read(root):
        # The links option only serves a current inbound index. Seed both test vaults as a server would.
        with library_scope():
            for scope, directory in (("vault", root), ("kb", pages.kb_root(root))):
                freshness.seed(root, scope, (
                    (str(path), freshness.stat_signature(path)) for path in pages.walk_vault_md(directory)
                ))
            assert pages.prime_inbound_index(root, eager=True)
        with request_scope(EXTERNAL):
            return [
                *(commands.op_read_memory(root, path=public_file, **options)
                  for options in ({}, {"include_raw": True}, {"links": True})),
                commands.op_read_memory(root, path=visible, links=True),
                commands.op_list_inbound_links(root, visible),
            ]

    restricted = read(vault)
    for forbidden in (FIRST, hidden, MEMORY_ID, private_file):
        assert forbidden not in json.dumps(restricted, default=str)
    assert public_file in json.dumps(restricted[-1])
    absent = tmp_path / "without-hidden-pages"
    shutil.copytree(vault, absent)
    (absent / private_file).unlink()
    (absent / private_file.removesuffix(".md")).unlink()
    (absent / hidden).unlink()
    initialize_vault_state_offline(absent, source="isolated file links comparison")
    assert json.dumps(read(absent), default=str, sort_keys=True, indent=2) == json.dumps(
        restricted, default=str, sort_keys=True, indent=2,
    )

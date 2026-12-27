"""The requests drawn for a comparison on a copy of a store: which ones, what they leave alone, and what both sides say.

The comparison with the engine needs the binary that ``EVERMATTER_READ_ENGINE_BINARY`` names.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import sys
import time
from collections import Counter
from importlib import import_module
from itertools import islice
from pathlib import Path
from typing import Any

import pytest

REPOSITORY = Path(__file__).resolve().parent.parent
# Behind this folder: some modules of `native` have the name of one here.
sys.path += [str(REPOSITORY / folder) for folder in ("benchmarks", "native")]

from anyio.from_thread import start_blocking_portal  # noqa: E402
from domain_pack_support import edited, files_of  # noqa: E402
from fastmcp import Client  # noqa: E402
from read_conformance import drawn, drawn_packs, drawn_reclassify  # noqa: E402
from test_drift_parity import waiting  # noqa: E402
from test_managed_collections_migration import coordinator_url  # noqa: E402, F401
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: E402, F401
from test_read_page_parity import SURFACE, owner_frame, save, store_vault  # noqa: E402

from evermatter import (  # noqa: E402
    capabilities,
    commands,
    init,
    kbdir,
    read_engine_client,
    source_taxonomy,
)
from evermatter import server as server_module  # noqa: E402
from evermatter.cli_ops import OpError  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402
from evermatter.domain_packs import format as pack_format  # noqa: E402
from evermatter.domain_packs import record, source  # noqa: E402
from evermatter.domain_packs.errors import PackError  # noqa: E402
from evermatter.governance.principal import library_scope  # noqa: E402

pytestmark = pytest.mark.timeout(400)

BINARY = "EVERMATTER_READ_ENGINE_BINARY"
RECLASSIFY = drawn.KINDS["reclassify-source"]
SEED, WANTED, PAGES = 7, 200, 30
HOLD = {"reason": "edited_by_you", "proposed": {"title": "Another shelf"}}


def install(root: Path, files: dict[str, bytes], *, parts: tuple[str, ...] = (), earlier: dict[str, bytes] | None = None) -> str:
    """Leave the record and the kept archives of an installed pack, with these `parts` held."""
    packs = [pack_format.parse(each) for each in (files, *([earlier] if earlier else []))]
    pack = packs[0]
    held = {name: {"id": name, "kind": "collection", "disposition": record.CREATED, "target": f"Records/{name}/_collection.md",
                   "held": HOLD} for name in parts}
    write(root, pack.id, {
        "id": pack.id, "version": pack.version, "state": record.INSTALLED, "plan_id": "p" * 64, "capabilities": [],
        "plan": {"parts": [], "source_digest": pack.digest}, "source": record.source_rel(pack.id, pack.version), "parts": held,
        "earlier_sources": {old.version: old.digest for old in packs[1:]}})
    for each, content in zip(packs, (files, earlier), strict=False):
        archive = root / record.source_rel(each.id, each.version)
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(source.zip_bytes(content))
    return pack.id


def write(root: Path, name: str, document: dict[str, Any] | None) -> None:
    """The record of a pack, or one that cannot be read."""
    path = root / record.record_rel(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{" if document is None else json.dumps({"record_version": 1, "pack": document}), encoding="utf-8")


def pages(root: Path) -> dict[str, str]:
    """Thirty captured pages of several kinds, and a note that links to one of them."""
    kinds = sorted(set(source_taxonomy.load_taxonomy(root).kinds) - source_taxonomy.reserved_path_kinds())
    base, made = kbdir.managed_join(""), {}
    for number in range(PAGES):
        kind = kinds[number % 7]
        header = "" if number == 3 else f"source_type: {'Old rope lists' if number == 4 else kind}\n"
        made[f"{base}Sources/Shelf/page-{number:02}.md"] = (
            f"---\ntype: source\ntitle: Invented page {number}\n{header}---\n\nOak and brass.\n")
    return {**made, f"{base}Notes/reader.md": "---\ntype: insight\ntitle: A reader\n---\n\n[[page-01]]\n"}


def digests(*folders: Path) -> dict[str, str]:
    return {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
            for folder in folders for path in ([folder] if folder.is_file() else sorted(folder.rglob("*"))) if path.is_file()}


@pytest.fixture(params=[kbdir.Layout.NESTED, kbdir.Layout.ROOT], ids=["nested", "root"])
def root(request, tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    """A served vault with two packs, one held part and thirty captured pages, whose store is at rest."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", request.param)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as vault, start_blocking_portal() as portal:
        with portal.wrap_async_context_manager(Client(server_module.build_server(require_auth=False))):
            for path, text in pages(vault).items():
                save(vault, path, text)
            install(vault, files_of("v2"), parts=("books",), earlier=files_of("v1"))
            install(vault, edited(files_of(), "pack.yaml", "id: reading-list", "id: tool-shelf"))
            until = time.monotonic() + 120
            while waiting(vault):
                assert time.monotonic() < until, "the store never came to rest"
                time.sleep(0.05)
            with capabilities.active_surface(SURFACE):
                yield vault


def take(kind: Any, root: Path, seed: int = SEED, most: int = WANTED) -> list[dict[str, Any]]:
    return list(islice(kind.draw(random.Random(seed), root, connection.store_path(root)), most))


def written(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def test_a_seed_draws_its_requests_again_and_leaves_the_store_and_the_vault_alone(root, caplog, capsys):
    store = connection.store_path(root)
    before = digests(store, root)
    with caplog.at_level(logging.DEBUG):
        proposals, packs = take(RECLASSIFY, root), take(drawn_packs, root)
        assert (take(RECLASSIFY, root), take(drawn_packs, root)) == (proposals, packs)
        others = take(RECLASSIFY, root, SEED + 1)
    assert digests(store, root) == before
    assert len({written(args) for args in proposals}) == len(proposals) == WANTED
    assert not {written(args) for args in proposals} >= {written(args) for args in others}
    # The first round names each page once.
    assert len({args["path"] for args in proposals[:PAGES]}) == PAGES
    # A pack gives few questions, so another seed gives the same ones in another order.
    assert len({written(args) for args in packs}) == len(packs) == 9
    assert any(take(drawn_packs, root, seed) != packs for seed in range(3))
    assert sorted(map(written, take(drawn_packs, root, SEED + 1))) == sorted(map(written, packs))
    told = caplog.text + "".join(capsys.readouterr())
    assert not any(word in told for word in ("page-0", "Invented page", "reading-list", "tool-shelf"))


def test_each_page_meets_each_kind_of_the_registry_once(root):
    taxonomy = source_taxonomy.load_taxonomy(root)
    drawn_for: dict[str, list[str]] = {}
    for args in take(RECLASSIFY, root, most=10_000):
        drawn_for.setdefault(Path(args["path"]).stem, []).append(args["source_kind"])
    assert len(drawn_for) == PAGES
    for name, kinds in drawn_for.items():
        known = {kind for kind in kinds if kind in taxonomy.kinds}
        assert len(kinds) == len(set(kinds)) and known == set(taxonomy.kinds), name
        # One that does not exist, and the page's own where the registry does not know it.
        assert len(kinds) - len(known) == 1 + (name == "page-04"), name
    assert "Old rope lists" in drawn_for["page-04"]


def python(kind: Any, root: Path, args: dict[str, Any]) -> Any:
    """Python's reply, or None where it answers with an error."""
    try:
        if kind is drawn_packs:
            return drawn_packs.answer(root, args)
        return getattr(commands, kind.function)(root, **args)
    except (OpError, PackError, ValueError):
        return None


@pytest.mark.skipif(BINARY not in os.environ, reason=f"{BINARY} names no engine")
def test_the_engine_says_what_python_says_and_python_says_it_twice(root, engine):  # noqa: F811
    client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    client.reopen_store(1)

    def asked(kind: Any, args: dict[str, Any]) -> read_engine_client.EngineReply:
        frame = owner_frame(root)
        if kind is drawn_packs:
            frame["state"]["packs"] = drawn_packs.frame_state(root)
            return client.request(drawn_packs.OPERATION, args, **frame)
        frame["state"] |= {part: getattr(import_module(f"evermatter.{module}"), function)(root)
                           for part, (module, function) in kind.state.items()}
        return client.request(kind.operation, args, **frame)

    until = time.monotonic() + 60
    while asked(drawn_packs, {"what": "list"}).reason == "store_closed":
        assert time.monotonic() < until, "the store never opened"
        time.sleep(0.05)
    for name, kind in (("packs", drawn_packs), ("reclassify-source", RECLASSIFY)):
        before = digests(root)
        served, refused, known = Counter(), Counter(), source_taxonomy.load_taxonomy(root).kinds
        waits = take(kind, root)
        while waits:
            args = waits.pop()
            oracle, reply = python(kind, root, args), asked(kind, args)
            assert written(python(kind, root, args)) == written(oracle), args
            if reply.status == "served":
                assert oracle is not None and written(reply.reply) == written(oracle), args
                assert reply.intents == [], args
                served[args.get("what", name)] += 1
            else:
                # Python answers with an error, or it takes the kind for a new one and would register it.
                assert reply.reason == "args_unported" and (oracle is None or args["source_kind"] not in known), args
                refused[reply.reason] += 1
            waits += kind.follow(args, oracle)
        assert digests(root) == before
        if name == "packs":
            assert set(served) == {"list", "held", "check"} and not refused
        else:
            assert served.total() > WANTED / 2 and refused, refused


def test_a_vault_without_a_pack_ends_the_draw(vault):
    assert take(drawn_packs, vault) == []
    write(vault, "tool-shelf", None)
    assert sorted(map(written, take(drawn_packs, vault))) == sorted(
        map(written, [{"what": "list"}, {"what": "held"}, {"what": "held", "limit": 1}]))


def test_a_check_is_drawn_only_for_an_archive_that_the_vault_keeps(vault):
    name = install(vault, files_of("v2"), earlier=files_of("v1"))
    versions = [pack_format.parse(files_of(version)).version for version in ("v1", "v2")]

    def checked() -> set[str | None]:
        return {args.get("version") for args in take(drawn_packs, vault) if args["what"] == "check"}

    assert checked() == {None, *versions}
    (vault / record.source_rel(name, versions[1])).unlink()
    assert checked() == {versions[0]}


def test_the_pages_of_a_list_follow_the_reply(vault):
    names = {install(vault, edited(files_of(), "pack.yaml", "id: reading-list", f"id: shelf-{number}"), parts=("books", "sessions"))
             for number in range(record.PAGE_SIZE + 3)}

    def walk(args: dict[str, Any]) -> list[dict[str, Any]]:
        replies = []
        while args:
            replies.append(drawn_packs.answer(vault, args))
            [args] = drawn_packs.follow(args, replies[-1]) or [None]
        return replies

    with library_scope():
        listed = walk({"what": "list"})
        held = [finding["meta"] for reply in walk({"what": "held", "limit": 5}) for finding in reply["findings"]]
    assert len(listed) == 2 and {pack["id"] for reply in listed for pack in reply["packs"]} == names
    assert len(held) == len({(meta["pack"], meta["part"]) for meta in held}) == 2 * len(names)
    assert drawn_packs.follow({"what": "check", "pack": "shelf-1"}, {"next": "x"}) == drawn_packs.follow({"what": "list"}, None) == []
    assert RECLASSIFY.follow({}, {"next": "x"}) == []


def test_packs_are_not_looked_for_below_the_root_of_another_vault(vault):
    install(vault, files_of())
    kbdir.bind(kbdir.Managed(kbdir.Layout.ROOT))
    for read in (lambda: take(drawn_packs, vault), lambda: drawn_packs.frame_state(vault)):
        with pytest.raises(RuntimeError, match="bind the managed root"):
            read()


def test_an_unknown_kind_is_not_nearly_a_known_one():
    taxonomy = source_taxonomy.core_taxonomy()
    for seed in range(50):
        assert taxonomy.resolve_kind(drawn_reclassify._unknown(random.Random(seed), taxonomy)).definition is None  # noqa: SLF001

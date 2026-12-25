"""Compare the engine's reads of a curation with Python's (``maintain_memory`` in the mode ``curation``).

Python is the oracle: ``commands.op_maintain_memory`` on the same vault. A reply must be the same text, with the keys in
Python's order at every depth. The runs come from Python's own ``propose``, ``apply`` and ``resume``, and a test writes a
file of a run by hand only for a shape that they do not make. Every case that the engine leaves to Python names the
reason, and each test counts what the engine served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import importlib
import json
import os
import random
import shutil
import sqlite3
import sys
import unicodedata
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
import test_review_parity as reviews  # noqa: E402
from read_conformance import drawn_curation  # noqa: E402
from read_conformance.drawn_reviews import KINDS  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
    underived,
)
from test_review_parity import page  # noqa: E402
from test_search_parity import serving  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    commands,
    curation,
    envelope,
    init,
    ownership_review,
    read_door_names,
    read_engine_client,
    read_engine_curation_state,
    review_state,
    source_corrections,
    vault,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import derivation  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

IDS = [f"0f8fad5b-d9cb-469f-a165-7086772895{at:02x}" for at in range(16)]


#: What an edit says when its page links nothing.
REVIEWED = {"relation_disposition": "reviewed_none", "relation_review_reason": "None fits."}


class Cut(BaseException):  # noqa: N818 - the end of a process is no error: nothing in a step may catch it
    """The process ends here."""


class Side(reviews.Side):
    """One vault with the engine open on it, and the two answers to a read of a curation."""

    def python(self, args: dict) -> str:
        return json.dumps(commands.op_maintain_memory(self.root, mode="curation", **args), ensure_ascii=False)

    def frame(self) -> dict:
        frame = owner_frame(self.root)
        frame["state"]["curation"] = read_engine_curation_state.curation_frame_state(self.root)
        return frame

    def ask(self, args: dict, **frame) -> read_engine_client.EngineReply:
        request = self.frame()
        for name, change in frame.items():
            request[name] = change(request[name])
        self.answered = self.engine.request("curation", {"mode": "curation", **args}, **request)
        return self.answered

    async def same(self, args: dict, refusals: tuple[str, ...] = (), formed: bool = True) -> dict | None:
        """As for a review, whose command this is not: the form is the one of ``maintain_memory``."""
        whole = await super().same(args, refusals, formed)
        if whole is not None:
            asked = {"mode": "curation", **args}
            self.passed = read_door_names.unrecorded("maintain_memory", asked, self.answered.reply, self.answered.records)
            assert not (formed and self.passed), (args, self.recorded, json.dumps(whole))
        return whole

    async def left(self, args: dict, reason: str, code: str) -> None:
        """Python answers this call with an error, and the engine leaves it to Python."""
        with pytest.raises(ValueError) as refused:
            await asyncio.to_thread(self.python, args)
        assert code in str(refused.value) or getattr(refused.value, "code", None) == code, refused.value
        await self.refused(args, reason)

    @property
    def insights(self) -> str:
        """The folder of the insights, below the managed root."""
        return "Notes/Insights/" if self.managed else "Insights/"

    async def call(self, action, *args, **options):  # noqa: ANN001, ANN201
        """Run a writing action of Python's curation as its service does."""
        return await asyncio.to_thread(
            store_media.on_store_thread, self.root, lambda: action(self.root, *args, **options))

    async def propose(self, *steps: tuple, title: str = "The tool shelf") -> dict:
        steps = [{"step_id": name, "kind": kind, "args": args} for name, kind, args in steps]
        return await self.call(curation.propose, {"version": 1, "title": title, "steps": steps})

    async def apply(self, sealed: dict) -> dict:
        return await self.call(
            curation.apply, run_id=sealed["run_id"], plan_id=sealed["plan_id"],
            expected_plan_fingerprint=sealed["plan_fingerprint"], why="The shelf wants it.")

    async def cut(self, monkeypatch, sealed: dict, barrier: str, passes: int = 0, action=None) -> None:  # noqa: ANN001
        """Apply the run, or resume it, and stop it at a barrier that it passed so many times before."""
        left = [passes]

        def fault(name: str) -> None:
            if name == barrier:
                left[0] -= 1
                if left[0] < 0:
                    raise Cut(name)

        monkeypatch.setattr(curation, "_fault_barrier", fault)
        with pytest.raises(Cut):
            await (action or self.apply)(sealed)
        monkeypatch.setattr(curation, "_fault_barrier", lambda _name: None)

    async def resume(self, sealed: dict) -> dict:
        return await self.call(curation.resume, run_id=sealed["run_id"], plan_id=sealed["plan_id"])

    def files(self, sealed: dict) -> Path:
        return curation.CurationStore(self.root).run_dir(sealed["run_id"])

    def open_pages(self, *names: str) -> dict:
        return {"curation_action": "work-item", "paths": [self.path(f"Shelf/{name}.md") for name in names]}


@pytest.fixture(params=list(reviews.LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **reviews.PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, reviews.LAYOUTS[request.param])


# --- The pages for a plan ----------------------------------------------------------------------


def test_a_work_item_shows_its_pages_exactly_as_python_does(side):
    most = 6000
    texts = {
        "Saw": page("Saw", "It cuts.\n", exomem_id=IDS[0]),
        "Windows": page("Windows", "one\ntwo\n").replace("\n", "\r\n"),
        "Open end": page("Open end", "no line end"),
        "Empty": "",
        "Whole": "é" * most,
        "Longer": "𝄞" * most + "é",
        "Marks": "tab\t \u2028 \x7f \x01 \"quoted\" \\ </script>\n",
        "Bibliothèque": page("Bibliothèque", "Les livres.\n", exomem_id=IDS[1]),
    }

    async def scenario():
        async with serving():
            await side.write({f"Shelf/{name}.md": text for name, text in texts.items()})
            told = {}
            for name in texts:
                reply = await side.same(side.open_pages(name))
                told[name] = reply["pages"][0]
                assert reply["truncation"]["disclosed"] == (name == "Longer")
            assert "\r\n" in told["Windows"]["content"] and told["Empty"]["chars"] == 0
            assert (told["Whole"]["chars"], told["Longer"]["chars"]) == (most, most + 1)
            await side.same(side.open_pages(*texts))

            # The order of the caller's names decides, and a page that is named twice is shown once.
            both = {**side.open_pages("Windows", "Saw", "Windows"), "refs": [
                f"evermatter://memory/{IDS[1]}", f" exomem://memory/{IDS[0].upper()} ", f"EVERMATTER://Memory/{IDS[0]}",
            ]}
            reply = await side.same(both)
            assert [Path(shown["path"]).stem for shown in reply["pages"]] == ["Bibliothèque", "Saw", "Windows"]
            served = await asyncio.to_thread(side.ask, both)
            assert {record["path"] for record in served.records} == {shown["path"] for shown in reply["pages"]}
            loose = f"  /{side.path('Shelf/Saw.md')} "
            await side.same({"curation_action": "work-item", "paths": [loose, loose.replace("/", "\\")]})

    asyncio.run(scenario())
    assert side.told == {"served": len(texts) + 3}


def test_a_work_item_that_python_refuses_goes_back(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Saw.md": page("Saw", "a", exomem_id=IDS[0]), "Shelf/Bibliothèque.md": page("B", "b"),
                              "Shelf/Twin 1.md": page("T1", "a", exomem_id=IDS[2]), "Shelf/Bytes.md": page("Bytes", "x"),
                              "Shelf/Twin 2.md": page("T2", "a", exomem_id=IDS[2])})
            asked = {"curation_action": "work-item"}
            await side.left(asked, "args_unported", "CURATION_WORK_ITEM_EMPTY")
            await side.left({**asked, "refs": [], "paths": []}, "args_unported", "CURATION_WORK_ITEM_EMPTY")
            await side.left({**asked, "run_id": "cur-20260101-000000000000"}, "args_unported", "INVALID_ARGUMENTS")
            await side.left({**asked, "hydration_recheck": 1}, "args_unported", "INVALID_HYDRATION_RECHECK")
            await side.left({**asked, "review_ref": "slip"}, "args_unported", "CURATION_ENTITY_REVIEW_REF_INVALID")
            await side.left({"curation_action": "sharpen"}, "args_unported", "INVALID_CURATION_ACTION")
            for name, code in {
                "Gone": "is unavailable", unicodedata.normalize("NFD", "Bibliothèque"): "is unavailable",
                "saw": "is unavailable", "../../Outside": "INVALID_CURATION_PATH", "a//b": "INVALID_CURATION_PATH",
            }.items():
                await side.left(side.open_pages(name), "name_unresolved", code)
            for below in ("Sources/Notes/Old.md", "sources/x.md", "_Schema/SKILL.md", "Ｒecords/x.md", "_trash/x.md",
                          "Evidence /x.md", "Workflow_Contract/x.md"):
                await side.left({**asked, "paths": [side.path(below)]}, "name_unresolved", "CURATION_TARGET_PROTECTED")
            await side.left({**asked, "refs": [f"evermatter://memory/{IDS[9]}"]}, "name_unresolved", "REFERENCE_NOT_FOUND")
            await side.left({**asked, "refs": [f"evermatter://memory/{IDS[2]}"]}, "name_unresolved", "AMBIGUOUS_REFERENCE")
            await side.left({**asked, "refs": ["evermatter://memory/slip"]}, "name_unresolved", "INVALID_REFERENCE")

            # A file beside the store is no page of it, in both.
            (side.root / side.path("Shelf/Loose.md")).write_text(page("Loose", "x"))
            await side.left(side.open_pages("Loose"), "name_unresolved", "is unavailable")
            # Python decodes an address, and reads a page of an archive. The engine leaves both.
            address = "evermatter://vault/" + side.path("Shelf/Saw.md").replace(" ", "%20")
            assert json.loads(await asyncio.to_thread(side.python, {**asked, "refs": [address]}))["pages"]
            await side.refused({**asked, "refs": [address]}, "name_unresolved")

    asyncio.run(scenario())
    assert side.told["name_unresolved"] == 17, side.told


def test_as_many_pages_as_python_opens_and_one_more(side):
    names = [f"Slip {at}" for at in range(13)]

    async def scenario():
        async with serving():
            await side.write({f"Shelf/{name}.md": page(name, f"{name}\n") for name in names})
            assert len((await side.same(side.open_pages(*names[:12])))["pages"]) == 12
            await side.left(side.open_pages(*names), "args_unported", "CURATION_WORK_ITEM_TOO_LARGE")
            # The count is of the names, not of the pages.
            await side.left(side.open_pages(*names[:1] * 13), "args_unported", "CURATION_WORK_ITEM_TOO_LARGE")

    asyncio.run(scenario())
    assert side.told == {"served": 1, "args_unported": 2}


def test_the_stored_page_counts_and_a_link_on_the_way_goes_back(side):
    async def scenario():
        async with serving():
            await side.write({f"Shelf/{name}.md": page(name, "kept\n") for name in ("Saw", "Plane", "Rasp")}
                             | {"Bench/Vise.md": page("Vise", "kept\n")})
            files = {name: side.root / side.path(f"Shelf/{name}.md") for name in ("Saw", "Plane", "Rasp")}
            # A file that waits for the stored bytes, and one that is not there yet.
            files["Saw"].write_text("edited beside the store\n")
            files["Plane"].unlink()
            for name in ("Saw", "Plane"):
                assert "kept" in (await side.same(side.open_pages(name)))["pages"][0]["content"]
            os.link(files["Rasp"], files["Rasp"].with_name("Second name.txt"))
            await side.refused(side.open_pages("Rasp"), "vault_layout")
            files["Plane"].symlink_to(files["Rasp"])
            await side.refused(side.open_pages("Plane"), "vault_layout")
            bench = side.root / side.path("Bench")
            bench.rename(bench.with_name("Bench beside"))
            bench.symlink_to(bench.with_name("Bench beside"))
            await side.refused({"curation_action": "work-item", "paths": [side.path("Bench/Vise.md")]}, "vault_layout")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "vault_layout": 3}


def test_a_page_that_waits_for_its_index_and_one_that_is_no_text(side, monkeypatch):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Saw.md": page("Saw", "a", exomem_id=IDS[0]), "Shelf/Vise.md": page("Vise", "a")})
            sealed = await side.propose(rename(side, "s", "Shelf/Saw.md", "Shelf/Ryoba.md"),
                                        rename(side, "v", "Shelf/Vise.md", "Shelf/Leg vise.md"))
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                changed = page("Saw", "Saved a moment ago.", exomem_id=IDS[1])
                await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: vault.batch_atomic_write(
                    [vault.PlannedWrite(path=side.root / side.path("Shelf/Saw.md"), content=changed)], vault_root=side.root))
                assert underived(side.root, side.path("Shelf/Saw.md"))
                shown = await side.same({"curation_action": "work-item", "refs": [f"evermatter://memory/{IDS[1]}"]})
                assert shown["pages"][0]["content"] == changed
                await side.same(side.open_pages("Saw"))
                await side.left({"curation_action": "work-item", "refs": [f"evermatter://memory/{IDS[0]}"]},
                                "name_unresolved", "REFERENCE_NOT_FOUND")
                assert reasons(await side.same(preview(sealed))) == [("Saw", "content hash changed")]
            # No save stores such bytes, so the row is written here.
            with contextlib.closing(sqlite3.connect(connection.store_path(side.root))) as store, store:
                store.execute("UPDATE store_pages SET body = CAST(? AS BLOB) WHERE path = ?", (b"\xff no text", side.path("Shelf/Vise.md")))
            await side.left(side.open_pages("Vise"), "page_unported", "is unavailable")
            # A plan is bound to the text of a page, and this one has none any more.
            assert reasons(await side.same(preview(sealed)))[-1] == ("Vise", "content hash changed")

    asyncio.run(scenario())
    assert side.told == {"served": 4, "name_unresolved": 1, "page_unported": 1}


def test_a_changed_registry_changes_the_identities_of_both(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Saw.md": page("Saw", "a")})
            first = (await side.same(side.open_pages("Saw")))["registry_ids"]
            before = await asyncio.to_thread(side.frame)
            relations = "relations:\n  sharpens:\n    description: One tool gives another its edge.\n    parent: relates_to\n"
            contract = "version: 1\nname: shop\n"
            await side.write({"_Schema/contracts/shop.yaml": contract, "_Schema/contracts/deep/inner.yaml": contract,
                              "_Schema/contracts/notes.txt.md": page("Notes", "x")})
            second = (await side.same(side.open_pages("Saw")))["registry_ids"]
            assert second["schemas"] != first["schemas"] and second["relations"] == first["relations"]
            await side.write({"_Schema/relation-registry.yaml": relations})
            # The frame of a worker that read the older registries.
            await side.refused(side.open_pages("Saw"), "registry_skew", state=lambda _now: before["state"])
            return await asyncio.to_thread(side.frame)

    after = asyncio.run(scenario())
    assert side.told == {"served": 2, "registry_skew": 1}
    assert after["state"]["curation"]["registries"]["overlays"]


async def interrupted(side, engine_process, args: dict, change) -> read_engine_client.EngineReply:  # noqa: ANN001
    """The reply to a request during which ``change`` runs: after the engine let the request in and read the files of a run,
    and before it reads a page. It is stopped where it lists the receipts of the corrections."""
    receipts = source_corrections.receipt_root(side.root)
    if not receipts.exists():
        receipts.mkdir(parents=True)
        for at in range(20_000):
            (receipts / f"note {at}.txt").touch()
    for _ in range(20):
        # The listing is kept while the folder does not change.
        (receipts / "note 0.txt").rename(receipts / "note.txt")
        (receipts / "note.txt").rename(receipts / "note 0.txt")
        frame = await asyncio.to_thread(side.frame)
        with reviews.held_at(receipts, engine_process) as reached:
            asking = asyncio.create_task(
                asyncio.to_thread(side.engine.request, "curation", {"mode": "curation", **args}, **frame))
            if during := await asyncio.to_thread(reached):
                change()
        served = await asking
        if during:
            return served
    raise AssertionError("the engine was never stopped in its listing")


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_call_leaves_the_reply_to_python(side, engine, rule):  # noqa: F811
    rules = access.access_config_path(side.root) if rule == "access" else (
        policy.governance_root(side.root) / "rules" / "shelf.yaml")

    def come() -> None:
        rules.parent.mkdir(parents=True, exist_ok=True)
        rules.write_text("excluded:\n  - Shelf/\n")

    async def scenario():
        async with serving():
            await side.write({"Shelf/Saw.md": page("Saw", "a")})
            sealed = await side.propose(rename(side, "m", "Shelf/Saw.md", "Shelf/Ryoba.md"))
            for args in (side.open_pages("Saw"), status(sealed), preview(sealed)):
                await side.same(args)
                served = await interrupted(side, engine[0], args, come)
                assert (served.status, served.reason) == ("not_served", "governance"), (args, served)
                rules.unlink()
                if rule == "governance":
                    rules.parent.rmdir()

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_a_run_that_goes_on_during_the_call_goes_back(side, engine):  # noqa: F811
    async def scenario():
        async with serving():
            await side.write({"Shelf/Saw.md": page("Saw", "a")})
            sealed = await side.propose(rename(side, "m", "Shelf/Saw.md", "Shelf/Ryoba.md"))
            state, receipts = side.files(sealed) / "state.json", side.files(sealed) / "receipts"
            for args, change in (
                (status(sealed), lambda: state.write_text(state.read_text() + " ")),
                (status(sealed), lambda: receipts.mkdir()),
                (preview(sealed), lambda: (side.files(sealed) / "identity.json").unlink()),
            ):
                before = state.read_bytes()
                await side.same(args)
                served = await interrupted(side, engine[0], args, change)
                assert (served.status, served.reason) == ("not_served", "page_unported"), (args, served)
                state.write_bytes(before)

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_a_run_that_another_process_carries_out_during_the_call_goes_back(side, engine):  # noqa: F811
    """Catches a status that has the receipts of one moment and the state of another."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            sealed = await side.propose(note("a", "chisel"))
            folder, before, after = side.files(sealed), side.root.parent / "before", side.root.parent / "after"
            shutil.copytree(folder, before)
            await side.apply(sealed)
            folder.rename(after)
            shutil.copytree(before, folder)
            assert (await side.same(status(sealed)))["phase"] == "proposed"
            served = await interrupted(
                side, engine[0], status(sealed), lambda: shutil.copytree(after, folder, dirs_exist_ok=True))
            assert (served.status, served.reason) == ("not_served", "page_unported"), served
            assert (await side.same(status(sealed)))["phase"] == "completed"

    asyncio.run(scenario())
    assert side.told["served"] == 2


# --- What became of a run ----------------------------------------------------------------------


def status(sealed: dict | str) -> dict:
    return {"curation_action": "status", "run_id": sealed if isinstance(sealed, str) else sealed["run_id"]}


def preview(sealed: dict | str) -> dict:
    return {**status(sealed), "curation_action": "preview"}


def note(name: str, slug: str, **more) -> tuple:
    return name, "create-note", {
        "title": f"The {slug}", "slug": slug, "content": f"## Observations\n\n- [finding] A {slug} is kept dry. ^{slug}\n",
        **REVIEWED, **more}


def insight(title: str, body: str, **front) -> str:
    return page(title, f"{body}\n\n## Observations\n\n- [finding] It is kept dry. ^dry\n", exomem_id=front.pop("id"), **front)


def edit(side: Side, name: str, slug: str, text: str, old: str, new: str) -> tuple:
    return name, "edit", {"path": side.path(f"{side.insights}{slug}.md"), "why": "Say more.", "operation": {
        "kind": "replace_string", "old_string": old, "new_string": new, "expected_hash": vault.content_hash(text), **REVIEWED}}


def rename(side: Side, name: str, old: str, new: str, **more) -> tuple:
    return name, "move", {"old_path": side.path(old), "new_path": side.path(new), **more}


def test_a_run_reads_the_same_at_each_of_its_steps(side, monkeypatch):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            sealed = await side.propose(note("a", "chisel"), note("b", "rasp"), note("c", "gouge"))
            phases = [await side.same(status(sealed))]
            assert (phases[0]["phase"], phases[0]["next_action"], phases[0]["active_step"]) == ("proposed", "apply", "a")
            # Stopped before its first step wrote anything, then with a receipt of one step and of two.
            await side.cut(monkeypatch, sealed, "after-prepared-state")
            phases.append(await side.same(status(sealed)))
            assert (phases[1]["phase"], phases[1]["recovery"]) == ("executing", "retry-uncommitted")
            (side.files(sealed) / "state.json").rename(side.files(sealed) / "state.txt")
            phases.append(await side.same(status(sealed)))
            assert (phases[2]["phase"], phases[2]["recovery"], phases[2]["active_step"]) == ("approved", None, "a")
            await side.cut(monkeypatch, sealed, "after-prepared-state", 1, action=side.resume)
            phases.append(await side.same(status(sealed)))
            await side.cut(monkeypatch, sealed, "after-terminal-receipt", action=side.resume)
            phases.append(await side.same(status(sealed)))
            assert [len(phase["committed_steps"]) for phase in phases] == [0, 0, 0, 1, 2]
            # A step that wrote its page and has no receipt yet: Python asks the page.
            await side.cut(monkeypatch, sealed, "after-leaf-witness", action=side.resume)
            assert json.loads(await asyncio.to_thread(side.python, status(sealed)))["recovery"] == "receipt-required"
            await side.refused(status(sealed), "page_unported")
            assert (await side.resume(sealed))["phase"] == "completed"
            last = await side.same(status(sealed))
            assert (last["phase"], last["next_action"], len(last["receipts"])) == ("completed", None, 3)
            assert "active_step" not in last
            served = await asyncio.to_thread(side.ask, status(sealed))
            named = {receipt["effect"]["path"] for receipt in last["receipts"]}
            assert named and named <= {record["path"] for record in served.records}
            assert all(record["revision"] for record in served.records), "each page of the run is there now"

    asyncio.run(scenario())
    assert side.told == {"served": 6, "page_unported": 1}


def test_a_run_of_each_kind_of_step_reads_the_same(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            texts = {"saw": insight("Saw", "It cuts.", id=IDS[0]), "file": insight("File", "It smooths.", id=IDS[1]),
                     "plane": insight("Plane", "See [[Saw]].", id=IDS[2])}
            await side.write({f"{side.insights}{name}.md": text for name, text in texts.items()}
                             | {"Shelf/Vise.md": page("Vise", "It holds."), "Shelf/Bench.md": page("Bench", "Has a [[Shelf/Vise]].")})
            path = side.path(f"{side.insights}saw.md")
            digest = vault.content_hash(texts["saw"])
            operations = (
                {"kind": "replace_body", "new_body": texts["saw"].split("---\n\n", 1)[1] + "\nMore.\n", "tags": ["wood"]},
                {"kind": "replace_tags", "tags": ["wood", "steel"]},
                {"kind": "edit_section", "heading": "Observations", "new_string": "- [finding] It is loud. ^loud"},
                {"kind": "patch_frontmatter", "field": "tags", "value": ["wood"]},
                {"kind": "batch_replace", "edits": [{"old_string": "It cuts.", "new_string": "It cuts wood."}]},  # The one that is applied.
            )
            plans = {operation["kind"]: [("e", "edit", {"path": path, "why": "Say more.", "operation": {
                **operation, "expected_hash": digest, **REVIEWED}})] for operation in operations}
            plans["entity"] = [("n", "create-entity", {"entity_type": "concept", "name": "Kerf", "summary": "The width of a cut."})]
            plans["supersede"] = [("s", "supersede", {
                "old_path": side.path(f"{side.insights}file.md"), "title": "Files", "note_type": "insight", "reason": "Clearer.",
                "content": "They smooth.\n\n## Observations\n\n- [finding] They wear. ^wear\n",
                **REVIEWED})]
            plans["move"] = [rename(side, "m", "Shelf/Vise.md", "Shelf/Leg vise.md"), ("r", "repoint-links", {})]
            for name, steps in plans.items():
                sealed = await side.propose(*steps, title=f"Plan {name}")
                assert (await side.same(status(sealed)))["phase"] == "proposed", name
                fresh = await side.same(preview(sealed))
                assert (fresh["binding_health"], fresh["blockers"], len(fresh["actions"])) == ("current", [], len(steps)), name
                if name in {"batch_replace", "entity", "supersede", "move"}:
                    assert (await side.apply(sealed))["phase"] == "completed", name
                    assert (await side.same(status(sealed)))["phase"] == "completed", name
                    # Its own steps changed the pages that it was sealed on.
                    assert (await side.same(preview(sealed)))["binding_health"] == "stale", name
            return 2 * len(plans) + 8

    count = asyncio.run(scenario())
    assert side.told == {"served": count}


def test_a_plan_that_accepts_a_relation_reads_the_same(side):
    """The relation queue of such a small vault offers nothing, so the step of an edit is turned into one that accepts."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            acorn = insight("Acorn", "It sprouts.", id=IDS[1])
            await side.write({f"{side.insights}acorn.md": acorn, f"{side.insights}birch.md": insight("Birch", "x", id=IDS[0])})
            sealed = await side.propose(edit(side, "r", "acorn", acorn, "It sprouts.", "It grows."))
            plan = json.loads((side.files(sealed) / "plan.json").read_text())
            # An edit that corrects a pointer is reversed in its own way.
            plan["binding_manifest"][0]["prepared"]["pointer"] = True
            reseal(side, sealed, plan)
            assert (await side.same(preview(sealed)))["compensation_classes"] == [curation.REVERT_POINTER_STEP_KIND]
            source, target = (side.path(f"{side.insights}{name}.md") for name in ("acorn", "birch"))
            plan["steps"][0].update(kind="accept-relation", args={
                "ref": "evermatter://review/slip", "why": "It fits.", "expected_hash": vault.content_hash(acorn),
                "expected_fingerprint": "a" * 24})
            binding = plan["binding_manifest"][0]
            binding.update(kind="accept-relation", effect_after=[{"path": source, "exists": True}], prepared={"candidate": {
                "from": source, "to": target, "relation_type": "supports", "method": "frontmatter_sources",
                "evidence": {"source_path": source, "field": "sources"}}})
            binding["postcondition"]["content_hash"] = None
            reseal(side, sealed, plan)
            shown = await side.same(preview(sealed))
            assert (shown["compensation_classes"], shown["binding_health"]) == (["supersede"], "current")
            await side.same(status(sealed))
            for asked in (preview(sealed), status(sealed)):
                served = await asyncio.to_thread(side.ask, asked)
                assert {source, target} <= {record["path"] for record in served.records}

    asyncio.run(scenario())
    assert side.told == {"served": 3}


def test_a_failed_step_reads_the_same(side, monkeypatch):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            saw = insight("Saw", "It cuts.", id=IDS[0])
            await side.write({f"{side.insights}saw.md": saw})
            told = []
            for first in ((), (note("a", "chisel"),)):
                sealed = await side.propose(*first, edit(side, "e", "saw", saw, "It cuts.", "It cuts wood."), title=f"Plan {len(first)}")
                await side.cut(monkeypatch, sealed, "after-prepared-state", len(first))
                await side.write({f"{side.insights}saw.md": saw + "\nChanged beside the run.\n"})
                try:
                    await side.resume(sealed)
                except curation.CurationError:
                    pass
                told.append(await side.same(status(sealed)))
                await side.write({f"{side.insights}saw.md": saw})
            return told

    alone, after = asyncio.run(scenario())
    assert alone["phase"] == "failed" and after["phase"] == "partial", (alone, after)
    assert alone["failed_step"] == after["failed_step"] == "e" and after["committed_steps"] == ["a"]


def rewrite(path: Path, change) -> None:  # noqa: ANN001
    """Change a file of a run as Python would write it."""
    held = json.loads(path.read_text())
    path.write_text(curation.canonical_json(change(held) or held))


def test_a_run_whose_files_python_does_not_write_goes_back(side):
    """Python calls such a run blocked, or refuses to read it. The engine never says anything of one."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            sealed = await side.propose(note("a", "chisel"), note("b", "rasp"))
            await side.apply(sealed)
            await side.same(status(sealed))
            folder = side.files(sealed)
            receipt, evidence = folder / "receipts/000-a/0001.json", next((folder / "evidence").iterdir())
            shapes = {
                "a changed receipt": (receipt, lambda held: held["effect"].update(kind="edit")),
                "a digest": (receipt, lambda held: held.update(result_digest="0" * 64)),
                "one more field": (receipt, lambda held: held.update(more=1)),
                "another step": (receipt, lambda held: held.update(ordinal=1)),
                "a step that is not there": (receipt, lambda held: held.update(ordinal=2)),
                "an outcome": (receipt, lambda held: held.update(outcome="done")),
                "evidence": (evidence, lambda held: held.update(leaf_identity="edit_memory")),
                "what is left": (evidence, lambda held: held["after"][0].update(content_hash="0" * 64)),
                "approval": (folder / "approval.json", lambda held: held.update(why="two\nlines")),
                "a blocked state": (folder / "state.json", lambda held: held.update(phase="blocked")),
            }
            for shape, (path, change) in shapes.items():
                before = path.read_bytes()
                rewrite(path, change)
                python = json.loads(await asyncio.to_thread(side.python, status(sealed)))
                assert python["phase"] == "blocked", shape
                await side.refused(status(sealed), "page_unported")
                path.write_bytes(before)
            broken = {
                "a title": (folder / "plan.json", lambda held: held.update(title="Another")),
                "a hash": (folder / "plan.json", lambda held: held["binding_manifest"][0].update(before_hash="0" * 64)),
                "an identity": (folder / "identity.json", lambda held: held.update(plan_id="0" * 64)),
            }
            for path, change in broken.values():
                before = path.read_bytes()
                rewrite(path, change)
                await side.left(status(sealed), "page_unported", "CURATION_PLAN_IDENTITY_MISMATCH")
                path.write_bytes(before)

            # A spelling that Python reads as it stands, and the engine does not: unsorted keys, spaces, a link, two names.
            plan = folder / "plan.json"
            before = plan.read_bytes()
            for text in (json.dumps(json.loads(before)), json.dumps(dict(reversed(json.loads(before).items())), separators=(",", ":"))):
                plan.write_text(text)
                assert json.loads(await asyncio.to_thread(side.python, status(sealed)))["phase"] == "completed"
                await side.refused(status(sealed), "page_unported")
            plan.write_bytes(b"\xff" + before)
            await side.left(status(sealed), "page_unported", "CURATION_ARTIFACT_CORRUPT")
            plan.write_bytes(before)
            await side.same(status(sealed))
            os.link(plan, side.root / "second name.json")
            await side.refused(status(sealed), "vault_layout")
            (side.root / "second name.json").rename(plan)
            (side.root / "second name.json").unlink(missing_ok=True)
            kept = folder / "plan kept.json"
            plan.rename(kept)
            plan.symlink_to(kept)
            await side.left(status(sealed), "vault_layout", "CURATION_PATH_UNSAFE")
            plan.unlink()
            await side.left(status(sealed), "name_unresolved", "CURATION_RUN_NOT_FOUND")
            for run, reason, code in (("cur-20260101-000000000000", "name_unresolved", "CURATION_RUN_NOT_FOUND"),
                                      ("cur-1", "args_unported", "INVALID_RUN_ID"), ("../runs", "args_unported", "INVALID_RUN_ID")):
                await side.left(status(run), reason, code)
            await side.left({"curation_action": "status"}, "args_unported", "INVALID_ARGUMENTS")

    asyncio.run(scenario())
    assert side.told["served"] == 2 and side.told["page_unported"] == 16, side.told


def test_a_compensated_run_and_a_started_rename_go_back(side, monkeypatch):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Vise.md": page("Vise", "It holds.")})
            sealed = await side.propose(rename(side, "m", "Shelf/Vise.md", "Shelf/Leg vise.md"))
            await side.cut(monkeypatch, sealed, "after-prepared-state")
            assert (await side.same(status(sealed)))["recovery"] == "retry-uncommitted"
            # In a vault of files a rename leaves its intent first. In this one the store holds the move, so it is written here.
            store, step = curation.CurationStore(side.root), {"step_id": "m"}
            operation = curation.operation_id(sealed["plan_id"], 0, step["step_id"])
            binding = store.load_plan(sealed["run_id"])["binding_manifest"][0]
            await side.call(lambda _root: curation._record_rename_intent(
                store, sealed["run_id"], plan_identity=sealed["plan_id"], step=step,
                operation_identity=operation, binding=binding))
            await side.refused(status(sealed), "page_unported")
            store.rename_intent_path(sealed["run_id"], operation).unlink()
            assert (await side.resume(sealed))["phase"] == "completed"
            await side.same(status(sealed))
            await side.call(curation.propose_compensation, run_id=sealed["run_id"])
            assert json.loads(await asyncio.to_thread(side.python, status(sealed)))["phase"] == "proposed"
            await side.refused(status(sealed), "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "page_unported": 2}


# --- Whether a plan still holds ----------------------------------------------------------------


def reasons(reply: dict) -> list[tuple[str, str]]:
    return [(Path(row["path"]).stem if "path" in row else row["registry"], row["reason"]) for row in reply["blockers"]]


def test_a_preview_names_what_changed_since_the_plan(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            crlf = page("Rasp", "It is rough.").replace("\n", "\r\n")
            texts = {"Saw": page("Saw", "It cuts."), "Plane": page("Plane", "It smooths."), "Rasp": crlf,
                     "Empty": page("Empty", ""), "Bibliothèque": page("Bibliothèque", "Les livres.")}
            pages = {f"Shelf/{name}.md": text for name, text in texts.items()}
            await side.write(pages)
            sealed = await side.propose(
                *(rename(side, f"m{at}", f"Shelf/{name}.md", f"Bench/{name}.md") for at, name in enumerate(texts)),
                note("n", "chisel"))
            fresh = await side.same(preview(sealed))
            assert (fresh["binding_health"], fresh["blockers"]) == ("current", [])
            assert fresh["plan_id"] == sealed["plan_id"] and "warnings" not in fresh

            # A page whose file was edited beside the store is as it was.
            (side.root / side.path("Shelf/Bibliothèque.md")).write_text("edited beside the store\n")
            assert (await side.same(preview(sealed)))["binding_health"] == "current"
            changed, absent = "content hash changed", "expected absence changed"
            for change, expected in (
                ({"Shelf/Saw.md": texts["Saw"] + "\n"}, [("Saw", changed)]),
                ({"Shelf/Rasp.md": texts["Rasp"].replace("\r\n", "\n")}, [("Rasp", changed)]),
                ({"Shelf/Empty.md": ""}, [("Empty", changed)]),
                ({"Bench/Plane.md": page("Plane", "Another.")}, [("Plane", absent)]),
            ):
                await side.write(change)
                stale = await side.same(preview(sealed))
                assert (stale["binding_health"], reasons(stale)) == ("stale", expected), change
                if "Bench/Plane.md" in change:
                    break
                await side.write({name: pages[name] for name in change})
            await side.write({"Shelf/Saw.md": "Another.", **{"_Schema/contracts/shop.yaml": "version: 1\nname: shop\n"}})
            stale = await side.same(preview(sealed))
            assert reasons(stale) == [("schemas", "registry identity changed"), ("Saw", changed), ("Plane", absent)]
            served = await asyncio.to_thread(side.ask, preview(sealed))
            named = {side.path(f"{folder}/{name}.md") for name in texts for folder in ("Shelf", "Bench")}
            assert named <= {record["path"] for record in served.records}

    asyncio.run(scenario())
    assert side.told == {"served": 7}


def test_a_page_that_is_gone_or_has_another_name_is_no_bound_page(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            composed, decomposed = (unicodedata.normalize(form, "Shelf/Bibliothèque.md") for form in ("NFC", "NFD"))
            names = ["Shelf/Saw.md", "Shelf/Plane.md", composed, "Shelf/Vise.md"]
            await side.write({name: page(Path(name).stem, "kept") for name in names})
            sealed = await side.propose(*(
                rename(side, f"m{at}", name, name.replace("Shelf", "Bench")) for at, name in enumerate(names)))
            assert (await side.same(preview(sealed)))["binding_health"] == "current"
            other = await side.propose(rename(side, "m", "Shelf/Saw.md", "Shelf/Ryoba.md"),
                                       rename(side, "v", "Shelf/Plane.md", "Shelf/plane 2.md"), title="Names")
            await side.apply(other)
            stale = await side.same(preview(sealed))
            assert reasons(stale) == [("Saw", "content hash changed"), ("Plane", "content hash changed")]

            # The other Unicode form of a name is another page, and a file beside the store is none.
            def beside(name: str) -> None:
                path = side.root / side.path(name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(page("Beside", "x"))

            for name in (decomposed, "Bench/Vise.md", "shelf/saw.md"):
                beside(name)
            assert reasons(await side.same(preview(sealed))) == reasons(stale)
            await side.write({decomposed.replace("Shelf", "Bench"): page("Other form", "x"), "Bench/plane.md": page("Other case", "x")})
            await side.same(preview(sealed))
            # Python asks the file of a moved page for its project, and this one has no stored page to record.
            beside("Shelf/Saw.md")
            assert reasons(json.loads(await asyncio.to_thread(side.python, preview(sealed)))) == reasons(stale)
            await side.refused(preview(sealed), "page_unported")
            (side.root / side.path("Shelf/Saw.md")).unlink()
            os.link(side.root / side.path("Shelf/Vise.md"), side.root / "Second name.md")
            await side.refused(preview(sealed), "vault_layout")

    asyncio.run(scenario())
    assert side.told == {"served": 4, "page_unported": 1, "vault_layout": 1}


def test_a_plan_says_what_it_could_not_look_for(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Vise.md": page("Vise", "It holds."), "Shelf/Bench.md": page("Bench", "Has a [[Shelf/Vise]].")})
            sealed = await side.propose(rename(side, "m", "Shelf/Vise.md", "Shelf/Leg vise.md"), ("r", "repoint-links", {}))
            held = json.loads((side.files(sealed) / "plan.json").read_text())
            for change, warned in ((True, True), (False, False)):
                held["binding_manifest"][1]["prepared"]["mentions_unchecked"] = change
                reseal(side, sealed, held)
                assert ("warnings" in await side.same(preview(sealed))) == warned
            held["binding_manifest"][1]["prepared"]["relations_left_out"] = [{"title": "Saw", "relation": "relates_to"}]
            reseal(side, sealed, held)
            assert "leave out" in json.loads(await asyncio.to_thread(side.python, preview(sealed)))["warnings"][0]
            await side.refused(preview(sealed), "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "page_unported": 1}


def reseal(side: Side, sealed: dict, plan: dict) -> None:
    """Write a plan that Python does not make in this vault, with its identity, as a run of its own."""
    store = curation.CurationStore(side.root)
    old = side.files(sealed)
    base = {name: value for name, value in plan.items() if name not in {"binding_manifest", "registry_ids"}}
    identity = curation._digest(plan)
    sealed.update(run_id=f"{sealed['run_id'][:13]}{identity[:12]}", plan_id=identity, plan_fingerprint=curation._digest(
        {"plan": base, "binding_manifest": plan["binding_manifest"], "registry_ids": plan["registry_ids"]}))
    folder = store.run_dir(sealed["run_id"])
    if folder != old:
        old.rename(folder)
    (folder / "plan.json").write_text(curation.canonical_json(plan))
    (folder / "identity.json").write_text(curation.canonical_json(
        {"version": 1, "plan_id": identity, "plan_fingerprint": sealed["plan_fingerprint"]}))


def test_a_derived_plan_is_shown_as_its_counts(side):
    count = 25

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            pages = {f"Shelf/Slip {at:02}.md": page(f"Slip {at:02}", f"Kept {at}.") for at in range(count)}
            saw = insight("Saw", "It cuts.", id=IDS[0])
            await side.write({**pages, f"{side.insights}saw.md": saw, "Shelf/Index.md": page("Index", "See [[Shelf/Slip 01]].")})
            steps = [rename(side, f"m{at}", name, name.replace("Shelf", "Bench")) for at, name in enumerate(pages)]
            steps += [edit(side, "e", "saw", saw, "It cuts.", "It cuts wood."), ("r", "repoint-links", {})]
            plan = {"version": 1, "title": "Clear the shelf",
                    "steps": [{"step_id": name, "kind": kind, "args": args} for name, kind, args in steps]}

            def seal(root: Path, approved: dict | None) -> dict:
                prepared = curation.prepare_proposal(root, plan, derived_by="relocate")
                return curation.seal_proposal(root, dataclasses.replace(prepared, summary=approved))

            plain = await side.call(seal, None)
            approved = await side.call(seal, {"steps": "all of them", "groups": {"slips": count}})
            shown = (await side.same(preview(plain)))["summary"]
            assert shown["moves"]["truncated"] and len(shown["moves"]["shown"]) == 20 and shown["moves"]["count"] == count
            assert (shown["corrected_in_place"]["count"], shown["referrers_rewritten"]) == (1, 1), shown
            assert list(shown["by_kind"]) == ["move", "edit", "repoint-links"]
            shown = await side.same(preview(approved))
            assert shown["summary"]["steps"] == "all of them" and "actions" not in shown and "ownership_question" not in shown
            assert list(shown["summary"])[-1] == "groups"
            await side.write({name: text + "\nMore.\n" for name, text in pages.items()})
            stale = await side.same(preview(plain))
            assert len(stale["blockers"]) == 20 and stale["blocker_count"] > count - 1, stale["blocker_count"]
            assert (await side.same(status(plain)))["phase"] == "proposed"

    asyncio.run(scenario())
    assert side.told == {"served": 4}


def test_the_question_names_the_steps_that_give_a_page_its_project(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            pages = {
                "kept": insight("Kept", "x", id=IDS[0], project="forge"), "two": insight("Two", "x", id=IDS[1], projects=["forge", "loom"]),
                "broad": insight("Broad", "x", id=IDS[2], project="forge", tags=["#Hub"]),
                "plain": insight("Plain", "x", id=IDS[3]), "same": insight("Same", "x", id=IDS[4], projects=["loom"]),
                "typed": insight("Typed", "x", id=IDS[5], project="forge", type=" Insight"),
            }
            await side.write({f"{side.insights}{name}.md": text for name, text in pages.items()}
                             | {"Shelf/Vise.md": page("Vise", "It holds.", project="forge", type="draft")})
            moves = [rename(side, f"m-{name}", f"{side.insights}{name}.md", f"{side.insights}{name}-2.md") for name in pages]
            sealed = await side.propose(*moves, rename(side, "m-shelf", "Shelf/Vise.md", "Shelf/Leg vise.md"))
            asked = (await side.same(preview(sealed)))["ownership_question"]
            named = {step["step_id"]: step["project"] for step in asked["steps"]}
            assert named.pop("m-kept") == "forge" and named.pop("m-same") == "loom" and "m-two" not in named, named
            assert named == {"m-typed": "forge"}, "a page of breadth, one without a project and one of no compiled type"

            # The file on disk is what Python reads for it. One that is not there is not asked about.
            file = side.root / side.path(f"{side.insights}kept.md")
            text = file.read_text()
            file.write_text(text.replace("forge", "loom"))
            asked = (await side.same(preview(sealed)))["ownership_question"]
            assert {"step_id": "m-kept", "project": "loom"} in asked["steps"]
            file.unlink()
            asked = (await side.same(preview(sealed)))["ownership_question"]
            assert "m-kept" not in {step["step_id"] for step in asked["steps"]}

            store = review_state.ReviewStateStore(side.root)
            store.set_disposition(ownership_review.CATEGORY, "quiet", why="intentional: asked before")
            assert "ownership_question" not in await side.same(preview(sealed))
            store.set_disposition(ownership_review.CATEGORY, "normal")
            assert "ownership_question" in await side.same(preview(sealed))

    asyncio.run(scenario())
    assert side.told == {"served": 5}


def test_a_question_about_many_steps_counts_the_rest(side, monkeypatch):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            notes = [note(f"n{at}", f"slip-{at}") for at in range(14)]
            sealed = await side.propose(*notes)
            assert "ownership_question" not in await side.same(preview(sealed))
            plan = json.loads((side.files(sealed) / "plan.json").read_text())
            for step in plan["steps"]:
                step["args"]["project"] = " forge "
            reseal(side, sealed, plan)
            asked = (await side.same(preview(sealed)))["ownership_question"]
            assert len(asked["steps"]) == 14 and ", and 2 more" in asked["question"]
            for step, more in zip(plan["steps"], ({"note_type": "insight"}, {"note_type": " Insight "}, {"note_type": "source"},
                                                  {"note_type": "no-such-type"}, {"project": ""}), strict=False):
                step["args"].update(more)
            reseal(side, sealed, plan)
            asked = (await side.same(preview(sealed)))["ownership_question"]
            assert [step["step_id"] for step in asked["steps"]][:3] == ["n0", "n1", "n5"]
            monkeypatch.setattr(envelope, "active", lambda _level=None: {"structural_suggestions": "off"})
            assert "ownership_question" not in await side.same(preview(sealed))

    asyncio.run(scenario())
    assert side.told == {"served": 4}


def test_a_plan_that_this_port_does_not_read_goes_back(side):
    """Python shows or refuses each of these plans in its own way."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            old, new = f"{side.insights}vise.md", f"{side.insights}leg-vise.md"
            await side.write({old: insight("Vise", "It holds.", id=IDS[0])})
            sealed = await side.propose(rename(side, "m", old, new, fields={"tags": ["steel"]}))
            await side.same(preview(sealed))
            plan = json.loads((side.files(sealed) / "plan.json").read_text())

            def first(held: dict) -> dict:
                return held["steps"][0]

            for change in (
                lambda held: first(held)["args"]["fields"].update(weight=1.5),
                lambda held: first(held)["args"].update(old_path=side.path("Sources/Vise.md")),
                lambda held: first(held)["args"].update(old_path="/" + side.path("Shelf/Vise.md")),
                lambda held: first(held)["args"].update(fields={}),
                lambda held: first(held)["args"].update(more=1),
                lambda held: first(held).update(step_id="-m"),
                lambda held: first(held).update(kind="fold-duplicate"),
                lambda held: first(held).update(kind="no-such-kind"),
                lambda held: held.update(steps=[]),
                lambda held: held.update(steps=held["steps"] * 2, binding_manifest=held["binding_manifest"] * 2),
                lambda held: held.update(title=" "),
                lambda held: held.update(title="t" * 501),
                lambda held: held.update(derived_by="slip"),
                lambda held: held.update(approval_summary={}),
                lambda held: held.update(entity_candidate={}),
                lambda held: held.update(episode_invocation_version=1),
                lambda held: held["binding_manifest"][0]["prepared"].update(episode={"episode": "sample"}),
                lambda held: held["binding_manifest"][0].update(effect_before=[]),
            ):
                held = json.loads(json.dumps(plan))
                change(held)
                reseal(side, sealed, held)
                for asked in (preview(sealed), status(sealed)):
                    served = await asyncio.to_thread(side.ask, asked)
                    assert served.status == "not_served" and served.reason in {"page_unported", "name_unresolved"}, held
                    side.told["left"] += 1

    asyncio.run(scenario())
    assert side.told == {"served": 1, "left": 36}


def test_a_link_to_a_run_and_two_receipts_of_one_step_go_back(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            sealed = await side.propose(note("a", "chisel"))
            await side.apply(sealed)
            receipts = side.files(sealed) / "receipts/000-a"
            again = json.loads((receipts / "0001.json").read_text())
            (receipts / "0002.json").write_text(curation.canonical_json({**again, "attempt": 2}))
            assert json.loads(await asyncio.to_thread(side.python, status(sealed)))["phase"] == "blocked"
            await side.refused(status(sealed), "page_unported")
            (receipts / "0002.json").write_bytes((receipts / "0001.json").read_bytes())
            assert (await side.same(status(sealed)))["phase"] == "completed", "a copy says nothing else"
            folder = side.files(sealed)
            folder.rename(side.root / "run beside")
            folder.symlink_to(side.root / "run beside")
            for asked in (status(sealed), preview(sealed)):
                await side.left(asked, "vault_layout", "CURATION_PATH_UNSAFE")

    asyncio.run(scenario())
    assert side.told == {"served": 1, "page_unported": 1, "vault_layout": 2}


# --- The requests of the conformance run -------------------------------------------------------


def test_the_drawn_requests_are_answered_or_refused_by_name(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({f"Shelf/Slip {at}.md": page(f"Slip {at}", f"Kept {at}.", exomem_id=IDS[at]) for at in range(9)})
            runs = [await side.propose(rename(side, "m", f"Shelf/Slip {at}.md", f"Bench/Slip {at}.md")) for at in range(3)]
            await side.apply(runs[0])
            store = connection.store_path(side.root)
            before = store.read_bytes()
            drawn = list(drawn_curation.draw(random.Random(5), side.root, store))
            assert drawn == list(drawn_curation.draw(random.Random(5), side.root, store))
            assert drawn != list(drawn_curation.draw(random.Random(6), side.root, store))
            assert store.read_bytes() == before
            assert len({json.dumps(args) for args in drawn}) == len(drawn) == 1_006
            source = Path(drawn_curation.__file__).read_text()
            assert not any(word in source for word in ("Slip", "Shelf", str(side.root)))
            # The table says how the comparison asks the engine.
            kind = KINDS["curation"]
            assert (kind.draw, kind.operation, kind.function) == (drawn_curation.draw, "curation", "op_maintain_memory")
            parts = {part: getattr(importlib.import_module(module), function)(side.root)
                     for part, (module, function) in kind.state.items()}
            assert {name: part for name, part in side.frame()["state"].items() if name in parts} == parts
            for args in [*drawn[:6], *drawn[6::40]]:
                args = {name: value for name, value in args.items() if name != "mode"}
                first = await asyncio.to_thread(side.python, args)
                assert first == await asyncio.to_thread(side.python, args)
                await side.same(args, ("name_unresolved",))
            return len(drawn[6::40]) + 6

    count = asyncio.run(scenario())
    assert side.told["served"] == count, side.told

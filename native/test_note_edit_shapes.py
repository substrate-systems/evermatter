"""Edits of stored notes (`edit_note`) in shapes on which the engine could save, or answer, otherwise than Python.

Each shape is served twice from copies of one small vault, by Python and by Python's door with the engine behind it
(`write_conformance`, candidate `served`), in both layouts. The engine may give such a call back. Each test says what a
person would see.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest native/test_note_edit_shapes.py``. Run as a program, the file is the child that
serves the cases.
"""

from __future__ import annotations

import os
import pickle
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "benchmarks"), str(HERE)]

SERVES = "EVERMATTER_READ_ENGINE_BINARY"
WHY = "An invented page that stands alone."
SOUND = "## Observations\n- [finding] The rope is dry ^rope\n- [decision] Paint the oak plank ^plank\n"

pytestmark = pytest.mark.timeout(1500)


def small_vault(_layout: str = "root", *_more: Any) -> list[tuple[str, dict[str, Any]]]:
    """The first saves of the vault, in place of the shared fixture's many."""
    return [("create_note", {"type": "insight", "title": title, "content": f"Words of the {title}.\n\n{text}", "unlinked_reason": WHY})
            for title, text in (("Harbor tide log", "## Observations\n- [finding] The tide was low ^one\n"),
                                ("Dockside memo", "## Observations\n- [decision] Oil the bell ^one\n- [finding] The rope is dry ^two\n"))]


def written(title: str, text: str, tags: str = "sources: []\ntags: [harbor]") -> str:
    """A page as a person writes it in an editor."""
    identity = uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_URL, title).bytes, version=4)
    return (f"---\ntype: insight\nevermatter_id: {identity}\ntitle: {title}\nstatus: active\ncreated: 2026-01-01\n"
            f"updated: 2026-01-01\n{tags}\n---\n\n# {title}\n\n{text}")


def served_cases() -> list[Any]:
    from write_conformance.cases import READ, SAVED, Case, Edit, Step
    from write_conformance.histories import ANOTHER

    def edit(note: Any, action: str, expect: str = SAVED, alone: bool = True, **more: Any) -> Step:
        def arguments(replies: list[Any]) -> dict[str, Any]:
            reason = {"unlinked_reason": WHY} if alone else {}
            return {"note": note(replies) if callable(note) else note, "why": "An invented change.", "action": action, **reason, **more}

        return Step("edit_note", arguments, expect)

    def looked(title: str) -> Step:
        return Step("read_page", {"page": title}, READ)

    pages = {"No last line end": SOUND + "\nThe end", "Left out ending": SOUND,
             "Taken name": f"{SOUND}\n## Decision\n- id: lamp\n\nHang the lamp\n",
             "Sand watch": SOUND + "\nStart at [[groyne]] today.\n",
             "Lone return": SOUND + "\nThe oak\ris dry.\n\n## After"}
    puts = [Edit(title, new=written(title, text)) for title, text in pages.items()]
    puts.append(Edit("Blank in the tags", new=written("Blank in the tags", SOUND, "sources:\ntags:\n- harbor\n\n- quay side")))
    # The file name of the first page leads to it, but the second has its title too.
    puts += [Edit(name, new=written(name, SOUND).replace(f"title: {name}", "title: Groyne"))
             for name in ("groyne", "second-groyne")]
    return [
        # The new note brings the index pages up to the pages of the other writer.
        Case("put", (Step(ANOTHER, {}, READ, meanwhile=tuple(puts)),
                     Step("create_note", {"type": "insight", "title": "First of all", "content": SOUND, "unlinked_reason": WHY}, SAVED))),
        Case("ending", (edit("No last line end", "set_fields", fields={"depth": 2}),
                        # Python makes this one in both twins: the engine sets no fraction.
                        edit("No last line end", "set_fields", alone=False, fields={"depth": 2.5}))),
        Case("tags", (edit("Blank in the tags", "set_tags", "UNRESOLVED_SOURCE_CITATION", tags=["quay"]), looked("Blank in the tags"))),
        Case("path", (looked("Left out ending"),
                      edit(lambda replies: replies[0]["path"].removesuffix(".md"), "set_fields", "NOT_FOUND", fields={"depth": 2}),
                      looked("Left out ending"))),
        Case("name", (edit("Taken name", "replace_text", "DUPLICATE_SEMANTIC_ANCHOR", old_text="Hang the lamp", new_text="Hang the lamp ^plank"),
                      looked("Taken name"))),
        Case("shared title", (edit("Sand watch", "replace_text", "STRING_NOT_FOUND", old_text="Start at [[Groyne]] today.",
                                   new_text="Start at dusk."),
                              edit("Sand watch", "replace_text", old_text="Start at [[groyne]] today.", new_text="Start at dusk."),
                              looked("Sand watch"))),
        Case("lone return", (edit("Lone return", "replace_section", heading="After", new_text="Words."), looked("Lone return"))),
    ]


@pytest.fixture(scope="module", params=["root", "nested"])
def twins(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """The steps of each twin by case and number, and how they differ."""
    if SERVES not in os.environ:
        pytest.skip(f"{SERVES} names no engine")
    from write_conformance import cli
    from write_conformance.cases import BY_ID

    out, chosen = tmp_path_factory.mktemp("differences"), served_cases()
    path = os.pathsep.join(str(HERE.parent / name) for name in ("src", "tests", "benchmarks", "native"))

    def run(arguments: list[str], log: Path, hash_seed: str, _seconds: int = 0) -> None:
        environment = {**os.environ, "PYTHONPATH": path, "EVERMATTER_DISABLE_EMBEDDINGS": "1", "PYTHONHASHSEED": hash_seed}
        with log.open("w", encoding="utf-8") as stream:
            done = subprocess.run([sys.executable, str(Path(__file__).resolve()), *arguments], check=False, stdout=stream,  # noqa: S603
                                  stderr=stream, timeout=900, env=environment)
        assert done.returncode == 0, log.read_text(encoding="utf-8")[-4000:]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(cli, "_child", run)
        for case in chosen:
            patch.setitem(BY_ID, case.id, case)
        found = cli.run_fixture("open", request.param, [case.id for case in chosen], cli.SERVED, out)
    assert found.broken == []
    steps = {role: {tuple(step["at"]): step for step in pickle.loads((out / f"{role}.pickle").read_bytes())["steps"]}  # noqa: S301
             for role in ("reference", "candidate")}
    told = {tuple(step.at): [f"{diff.cls} | {diff.example}" for diff in step.diffs] for step in found.steps}
    return {"python": steps["reference"], "engine": steps["candidate"], "told": told}


def test_a_reason_that_a_page_stands_alone_is_kept(twins) -> None:
    """A person sets a field on a page whose file has no line end at its end, and says why the page has no link. Catches a
    reason that is filed where Python does not find it, so that the next edit is refused and asks for the reason again."""
    python, engine = (twins[side]["ending", 1]["says"] for side in ("python", "engine"))
    assert twins["engine"]["ending", 0]["python_made"] is None, "the engine did not make the save that this test is about"
    assert (engine, twins["told"]["ending", 0], twins["told"]["ending", 1]) == (python, [], [])


def test_a_tag_does_not_become_a_source(twins) -> None:
    """A person sets new tags on a page whose list of tags has an empty line in it, below an empty `sources:`. Python
    refuses the save, since an old tag would stand there as a source. Catches a page that cites a source nobody has."""
    python, engine = (twins[side]["tags", 0]["says"] for side in ("python", "engine"))
    sources = [twins[side]["tags", 1]["reply"]["frontmatter"].get("sources") for side in ("python", "engine")]
    assert (engine, sources[1]) == (python, sources[0])
    assert twins["told"]["tags", 0] == twins["told"]["tags", 1] == []


def test_a_name_that_a_unit_of_the_page_has_is_not_given_again(twins) -> None:
    """A person ends the text of a section with a name that a line of the page has already. Python refuses that. Catches a
    page in which a link to that name leads to two places."""
    python, engine = (twins[side]["name", 0]["says"] for side in ("python", "engine"))
    assert engine == python
    assert twins["told"]["name", 0] == twins["told"]["name", 1] == []


def test_a_field_is_set_only_where_the_path_names_a_file(twins) -> None:
    """A person sets a field on a page by its path without the ending. Python says that no such path exists and saves
    nothing. Catches an engine that changes the page."""
    python, engine = (twins[side]["path", 1]["says"] for side in ("python", "engine"))
    assert engine == python
    assert twins["told"]["path", 1] == twins["told"]["path", 2] == []


def test_a_link_to_a_page_that_shares_its_title_is_edited_as_it_is_stored(twins) -> None:
    """A person edits a line with a link to one of two pages of the same title. The page shows the stored link, so an edit
    that quotes the shared title finds nothing. Catches an engine that takes the title for the name of one page."""
    for step in range(3):
        assert twins["engine"]["shared title", step]["says"] == twins["python"]["shared title", step]["says"]
        assert twins["told"]["shared title", step] == []


def test_a_section_behind_a_lone_carriage_return_is_replaced(twins) -> None:
    """A person replaces the last section of a page that has a carriage return inside a line. The reader of the headings
    ends a line there, and an edit of the lines does not, so Python makes the save. Catches an engine that ends, and every
    save with it, or that replaces other lines."""
    assert twins["engine"]["lone return", 0]["python_made"] == "page_unported"
    assert twins["python"]["lone return", 0]["says"] == twins["engine"]["lone return", 0]["says"] == "saved"
    assert twins["told"]["lone return", 0] == twins["told"]["lone return", 1] == []


def main(given: list[str]) -> int:
    """A twin of the service, in a process of its own."""
    from read_conformance import fixtures
    from write_conformance import child
    from write_conformance.cases import BY_ID

    fixtures.steps = small_vault
    BY_ID.update({case.id: case for case in served_cases()})
    return child.main(given)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

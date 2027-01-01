"""A remark that is added to a page (`add_observation`), by the engine and by Python on twin stores.

Every page, registry and remark here is invented. The twins, their clock, their ids and the comparison row by row are
those of `write_conformance` (candidate ``served``), as in `test_shadowed_relation`. One small vault holds a page of each
kind that a remark can meet, and stands in both layouts under a registry of relations of each kind.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_observation_page_kinds.py`` and the engine that
``EVERMATTER_READ_ENGINE_BINARY`` names. ``EVERMATTER_OBSERVATION_SEED`` and ``EVERMATTER_OBSERVATION_REMARKS`` make another run of the
generator or a longer one. Run as a program, the file is the child that serves the cases.
"""

from __future__ import annotations

import json
import os
import pickle
import random
import subprocess
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path
from typing import Any

import pytest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "benchmarks"), str(HERE)]

SERVES, PLAN = "EVERMATTER_READ_ENGINE_BINARY", "EVERMATTER_OBSERVATION_PLAN"
ADD, WHY = "add_observation", "An invented page that stands alone."
TIDE, MEMO, LEDGER = "Harbor tide log", "Dockside memo", "Sail loft ledger"
OVERLAY = "_Schema/relation-registry.yaml"
#: How long a page file of the other hand waits to be written, by the machine's own clock and not by the one of the twins.
REAL_CLOCK = "$.reply.diagnostics.operational.projection."


def _extension(name: str, parent: str = "supports", *rows: str) -> str:
    return "".join(f"{line}\n" for line in (f"  {name}:", f"    parent: {parent}", "    description: An invented meaning", *rows))


def _registry(*extensions: str) -> str:
    return "schema_version: 1\nextensions:\n" + "".join(extensions)


#: A registry of the vault's own relations by name. Python saves beside each of them.
REGISTRIES: dict[str, str | None] = {
    "none": None,
    "sound": _registry(_extension("vault.moored_by", "supports", "    aliases: [moored by]")),
    "shadow": _registry(_extension("vault.leans_on", "supports", "    aliases: [depends_on]")),
    "family": _registry(_extension("vault.moored_by", "supports", "    family: invented_family")),
    "field": _registry(_extension("vault.moored_by", "supports", "    colour: green")),
    "ends": _registry(_extension("vault.moored_by", "supports", "    endpoints: {subject: [nobody at all]}")),
    "label": _registry(_extension("vault.moored_by", "supports", "    label: moored quietly by")),
    "many": _registry(*(_extension(f"vault.rope_{number:02d}", "supports", "    colour: green") for number in range(40))),
}

#: Pages that other programs left in the vault: the lines of the header below its title, and the body.
UNITS = "\n\n## Observations\n- [finding] The {} is dry ^one\n"
BELL = "- [finding] The bell rang twice"
PAGES: dict[str, tuple[str, str]] = {
    "Equal bells": ("", f"# Equal bells\n\nWords.\n\n## Observations\n{BELL}\n{BELL} ^bell-one\n{BELL}\n{BELL} ^bell-two\n{BELL}\n"),
    "Equal kinds": ("", "# Equal kinds\n\n" + "## Finding\n- category: finding\n\nThe rope is wet.\n\n## Musing aloud\n- category: finding\n\n"
                    "The rope is wet.\n\n## Finding\n- category: finding\n\nThe rope is wet.\n\n## Observations\n"
                    f"{BELL}\n\n### Musing aloud\n\n{BELL}\n"),
    "Loose end": ("", "# Loose end\n\nWords without a last line end."),
    "Loose list": ("", f"# Loose list\n\n## Observations\n{BELL}"),
    "Stated harbor": (f"related: {TIDE}\n", f"# Stated harbor\n\nWords.\n\n## Relations\n- supports [[{MEMO}]]\n\n## Observations\n{BELL}\n"),
    "Quoted harbor": ("", f"# Quoted harbor\n\nWords.\n\n- supports `[[{LEDGER}]]` and [[{TIDE}]]\n\n## Observations\n{BELL}\n"),
    "Leaning harbor": ("", f"# Leaning harbor\n\nWords.\n\n## Relations\n- depends_on [[{TIDE}]]\n"),
    "Bare page": ("", "# Bare page\n"),
    "Two headers": ("", f"---\ntype: insight\ntitle: Another title\n---\n# Two headers\n\nWords.\n\n## Observations\n{BELL}\n"),
    "Ruled page": ("", f"# Ruled page\n\nWords.\n\n---\n\nMore words.\n\n## Observations\n\n{BELL}\n\n## Later\n\nThe end.\n\n\n"),
    "Fenced page": ("", f"# Fenced page\n\n```\n## Observations\n{BELL}\n```\n\n~~~\nopen\n~~~\n"),
    "Named blocks": ("", "# Named blocks\n\n## Finding\n- category: finding\n- id: rope-one\n\nThe rope is wet. ^rope-one\n\nIt dries. ^rope-two\n"),
    "Archived pier": ("status: archived\n", f"# Archived pier\n\n## Observations\n{BELL}\n"),
    "Broad pier": ("tags: [hub]\n", f"# Broad pier\n\n## Observations\n{BELL}\n"),
    "Odd label": ("sensitivity: [tidal secret]\n", f"# Odd label\n\n## Observations\n{BELL}\n"),
    "Dated twice": ("updated: 2025-01-01\n", "# Dated twice\n\nupdated: no\n\n## Observations\n"),
    "Twice listed": ("", f"# Twice listed\n\n## Observations\n{BELL}\n\n## Observations\n{BELL}\n"),
    "Return ends": ("", f"# Return ends\r\n\r\n## Observations\r\n{BELL}\r\n"),
    "Linking pier": ("", f"# Linking pier\n\nSee [[{TIDE}]], [[Nobody at sea]] and [[linking pier]].\n\n## Observations\n{BELL}\n"),
    # The two pages that only a loose name leads to: one in a header without brackets, one behind another link.
    "Lone jetty": ("", f"# Lone jetty\n\n## Observations\n{BELL}\n"),
    "Lone mooring": ("", f"# Lone mooring\n\n## Observations\n{BELL}\n"),
    "Header names": ("related: lone JETTY\n", "# Header names\n\nWords.\n"),
    "Last link": ("", f"# Last link\n\nWords.\n\n- supports [[{LEDGER}]] and `[[Lone mooring]]`\n"),
    "Moored skiff": ("", f"# Moored skiff\n\nWords.\n\n- moored_by [[{TIDE}]]\n- moored by [[{MEMO}]]\n"),
    "Two sections": ("", f"# Two sections\n\n## Observations\n{BELL}\n### Night\n- [decision] Close the gate #night (late)\n\n## Decision\n- category: decision\n\nClose it.\n"),
}
#: Two pages with one title, in the folders of two types.
ALIKE = "Twin pier"


def _page(title: str, number: int, header: str, body: str, kind: str = "insight") -> str:
    text = f"---\ntype: {kind}\ntitle: {title}\nevermatter_id: 00000000-0000-4000-8000-{number:012x}\n{header}---\n"
    return (text.replace("\n", "\r\n") if "\r\n" in body else text) + body


def _put(registry: str | None) -> Any:
    """Another program's pages, and its registry. The read that takes these arguments follows both."""
    def put(replies: list[Any]) -> dict[str, Any]:
        from write_conformance import between

        from evermatter.kbdir import managed_join
        from evermatter.vault_store.write import Origin, PagePut, StoreChange, commit

        folder = replies[0]["path"].rpartition("/")[0]
        found = {f"{folder}/{title}.md": _page(title, 0x100 + number, *page) for number, (title, page) in enumerate(PAGES.items())}
        for number, (beside, kind) in enumerate(((folder, "insight"), (folder.replace("Insights", "Patterns"), "pattern"))):
            found[f"{beside}/{ALIKE}{number or ''}.md"] = _page(ALIKE, 0x200 + number, "", f"# {ALIKE}\n\n## Observations\n{BELL}\n", kind)
        if registry is not None:
            found[managed_join(OVERLAY)] = registry
        found |= {f"{folder}/{title}.md": text for title, text in _plan().get("pages", {}).items()}
        puts = tuple(PagePut(path, text.encode()) for path, text in found.items())
        between.with_writer(Path(os.environ["EVERMATTER_VAULT_PATH"]), lambda writer: commit(
            writer, StoreChange(Origin.GOVERNED, "another hand", puts=puts)))
        return {"page": TIDE}

    return put


def small_vault(*_layout: Any) -> list[tuple[str, Any]]:
    """The first saves of the vault, in place of the shared fixture's many, then the pages of another hand."""
    pages = [("create_note", {"type": "insight", "title": title, "content": f"Words of the {title}.{UNITS.format(thing)}",
                              "unlinked_reason": WHY})
             for title, thing in ((TIDE, "quay"), (MEMO, "bell"), (LEDGER, "sail"))]
    entity = ("manage_memory", {"operation": "connections.create_entity", "arguments": {
        "entity_type": "organization", "name": "Marlowe Tide Cooperative", "summary": "An invented cooperative that fishes the harbor.",
        "aliases": ["Marlowe Co-op"]}})
    return [*pages, entity, ("read_page", _put(_plan()["registry"]))]


# --- the remarks --------------------------------------------------------------------------------

NOTES = [TIDE, MEMO, LEDGER, "Marlowe Tide Cooperative", *PAGES, ALIKE, "No such pier"]
WORDS = ["The tide was low", "The bell rang twice", "The rope is wet.", "Öl on the 港 quay", "Boats 🛶 came in", "A gull's \"cry\""]
STARTS = ["", "", "", "", "\n\n", "- ", "- [finding] ", "* ", "1. ", "# ", "## Observations ", "```\n", "> ", "[ ] ", "[x] ", "  ", "^one ",
          "supports: ", "- supports [[Dockside memo]] "]
LINKS = [f"[[{TIDE}]]", f"[[{TIDE.lower()}]]", f"[[{TIDE}.md]]", f"[[{MEMO}#Observations]]", f"[[{MEMO}#^one|the bell]]", "[[Nobody at sea]]",
         "[[Sven of the shoal]]", f"[[{ALIKE}]]", "`[[Dockside memo]]`", "[[chart of reefs.pdf]]", "![[Dockside memo]]", "[[|]]", "[[ ]]",
         "[[Equal bells]]", "[[Marlowe Tide Cooperative]]", "[the memo](Dockside%20memo.md)", "[[#Observations]]"]
ENDS = ["", "", "", "", "\n\n", "\n", " #harbor", " #harbor (late watch)", " (late watch)", " ^own-name", " ^bell-one", "\n```", "\n\n- [finding] Two",
        "\n\n## Finding\n\nTwo", "\n\nA second line", " \\", "\t", " #", " ()", "\u2028", " \u00a0"]
CATEGORIES = ["finding", "finding", "finding", "decision", "finding, decision", "barnacle talk", "Finding", "risk", "???", " finding "]
RELATIONS = ["supports", "refines", "depends_on", "core:depends_on", "Depends on", "relates_to", "links_to", "supersedes", "derived_from",
             "vault.leans_on", "vault.moored_by", "moored by", "nobody_knows", "contradicts"]
ENDS_OF_LINKS = [TIDE, MEMO, f"{MEMO}#one", f"[[{LEDGER}]]", "Equal bells#bell-one", "No such pier", ALIKE, "Marlowe Tide Cooperative", "Stated harbor"]


def drawn(seed: str, count: int) -> list[dict[str, Any]]:
    """So many remarks. Most of them have one odd thing, because each one that is refused hides the others of its call."""
    draw, made = random.Random(seed), []
    for number in range(count):
        text = [draw.choice(WORDS)]
        given: dict[str, Any] = {"note": draw.choice(NOTES), "category": "finding", "unlinked_reason": WHY, "detail": "full"}
        if draw.random() < 0.6:
            text[0] += f" {number}"
        for odd in draw.choices(["start", "end", "link", "category", "kind", "dates", "tags", "anchor", "relation", "alone", "none"], k=draw.choice([1, 1, 2, 3])):
            if odd == "start":
                text.insert(0, draw.choice(STARTS))
            elif odd == "end":
                text.append(draw.choice(ENDS))
            elif odd == "link":
                text.insert(draw.choice([0, len(text)]), f" {draw.choice(LINKS)} ")
            elif odd == "category":
                given["category"] = draw.choice(CATEGORIES)
            elif odd == "kind":
                given["kind"] = draw.choice(["hypothesis", "decision", "finding", "observation", "musing"])
            elif odd == "dates":
                given.update(draw.choice([{"as_of": "2026-02-01"}, {"until": "2026-03-01"}, {"as_of": "2026-02-01", "until": "2026-03-01"},
                                          {"as_of": "2026-04-01", "until": "2026-03-01"}, {"kind": "hypothesis", "check_by": "2026-05-01"}]))
            elif odd == "tags":
                given.update(draw.choice([{"tags": ["harbor"]}, {"tags": ["Harbor Side", "late"]}, {"context": "late watch"},
                                          {"context": f"see [[{TIDE}]]"}, {"tags": ["harbor"], "context": "a (b)"}]))
            elif odd == "anchor":
                given["anchor"] = draw.choice(["own-name", "one", "bell-one", f"name-{number}", "Odd Name", "^own"])
            elif odd == "relation":
                given["links"] = [{"relation": draw.choice(RELATIONS), "page": draw.choice(ENDS_OF_LINKS)} for _ in range(draw.choice([1, 1, 2]))]
            elif odd == "alone":
                del given["unlinked_reason"]
                given["unlinked_reason"] = None
        given["text"] = "".join(text)
        made.append({name: value for name, value in given.items() if value is not None})
    return made


def _plan() -> dict[str, Any]:
    return json.loads(os.environ[PLAN])


def cases(plan: dict[str, Any]) -> list[Any]:
    """The cases of one vault: the remarks of its plan, each as a step that Python may answer as it likes."""
    from write_conformance.cases import ANY, Case, Edit, Step

    found = []
    for name, remarks in plan["cases"].items():
        steps = []
        for remark in remarks:
            remark = dict(remark)
            meanwhile = tuple(Edit(*edit) for edit in remark.pop("meanwhile", ()))
            steps.append(Step(remark.pop("tool", ADD), remark, ANY, meanwhile=meanwhile))
        found.append(Case(name, tuple(steps)))
    return found


def twins(
    registry: str, layout: str, chosen: dict[str, list[dict[str, Any]]], out: Path, pages: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Serve these remarks on two copies of the vault. Returns each step of both by case and number, and what differs."""
    from write_conformance import cli
    from write_conformance.cases import BY_ID

    plan = {"registry": REGISTRIES[registry], "cases": chosen, "pages": pages or {}}
    path = os.pathsep.join(str(HERE.parent / name) for name in ("src", "tests", "benchmarks", "native"))

    def run(arguments: list[str], log: Path, hash_seed: str, _seconds: int = 0) -> None:
        environment = {**os.environ, "PYTHONPATH": path, "EVERMATTER_DISABLE_EMBEDDINGS": "1", "PYTHONHASHSEED": hash_seed, PLAN: json.dumps(plan)}
        with log.open("w", encoding="utf-8") as stream:
            done = subprocess.run([sys.executable, str(Path(__file__).resolve()), *arguments], check=False, stdout=stream,  # noqa: S603
                                  stderr=stream, timeout=3600, env=environment)
        assert done.returncode == 0, log.read_text(encoding="utf-8")[-4000:]

    out.mkdir(parents=True, exist_ok=True)
    BY_ID.update({case.id: case for case in cases(plan)})
    cli._child = run
    found = cli.run_fixture("open", layout, [*chosen], cli.SERVED, out)
    steps = {role: {tuple(step["at"]): step for step in pickle.loads((out / f"{role}.pickle").read_bytes())["steps"]}  # noqa: S301
             for role in ("reference", "candidate")}
    told: dict[tuple[str, int], list[str]] = {}
    for step in found.steps:
        if diffs := [f"{diff.cls} | {diff.example}" for diff in step.diffs if not diff.cls.startswith(REAL_CLOCK)]:
            told[tuple(step.at)] = diffs
    return {"python": steps["reference"], "engine": steps["candidate"], "told": told, "broken": found.broken, "audit": found.audit}


def remark(note: str, text: str, **more: Any) -> dict[str, Any]:
    given = {"note": note, "category": "finding", "text": text, "unlinked_reason": WHY, "detail": "full", **more}
    return {name: value for name, value in given.items() if value is not None}


#: Each stands for a line of the engine that no other test noticed when it was changed. A pause ends before every fifth.
CHOSEN = [
    remark("Lone jetty", "The jetty stands"),
    remark("Lone mooring", "The mooring holds", unlinked_reason=None),
    remark("Moored skiff", "The skiff turns"),
    remark("Equal bells", "The bell rang twice"),
    remark("Loose list", "The list grows", detail=None),
    remark("Last link", "A late word", unlinked_reason=None),
]
#: The two vaults of the run, one of each layout. The registry of the first has a warning, and the other's is sound.
VAULTS = {"family": "root", "sound": "nested"}


def _served(given: tuple[str, int, Path, str]) -> dict[str, Any]:
    seed, count, out, registry = given
    return twins(registry, VAULTS[registry], {"chosen": CHOSEN, "drawn": drawn(f"{seed} {registry}", count)}, out / registry)


@pytest.fixture(scope="module")
def served(tmp_path_factory: pytest.TempPathFactory) -> dict[str, dict[str, Any]]:
    """Both vaults by the name of their registry. Each is served in a process of its own, at the same time."""
    if SERVES not in os.environ:
        pytest.skip(f"{SERVES} names no engine")
    seed, count = os.environ.get("EVERMATTER_OBSERVATION_SEED", "quiet harbor"), int(os.environ.get("EVERMATTER_OBSERVATION_REMARKS", "5"))
    out = tmp_path_factory.mktemp("remarks")
    with ProcessPoolExecutor(len(VAULTS), get_context("spawn")) as pool:
        found = dict(zip(VAULTS, pool.map(_served, [(seed, count, out, registry) for registry in VAULTS]), strict=True))
    assert {name: vault["broken"] for name, vault in found.items()} == {name: [] for name in VAULTS}
    return found


def _of(vault: dict[str, Any], case: str, what: str, side: str = "engine") -> list[Any]:
    return [step[what] for at, step in sorted(vault[side].items()) if at[0] == case]


def _contract(step: dict[str, Any]) -> dict[str, Any]:
    return step["reply"]["diagnostics"]["leaf_result"]["semantic"]["contract_result"]


pytestmark = pytest.mark.timeout(3600)


def test_the_engine_answers_drawn_remarks_as_python_does(served) -> None:
    """A person adds remarks of every odd form to pages of every kind. Catches any row, file, log line or answer that the
    engine leaves otherwise than Python, and a run in which the engine made no save."""
    from evermatter import save_audit

    made: Counter[str] = Counter()
    for name, vault in served.items():
        assert {at: told for at, told in vault["told"].items() if at[0] == "drawn"} == {}, name
        assert _of(vault, "drawn", "says") == _of(vault, "drawn", "says", "python")
        assert vault["audit"]["state"] in save_audit.SOUND
        made.update(by or "core" for by in _of(vault, "drawn", "python_made"))
    print(f"who made the drawn saves: {dict(made)}")
    assert made["core"]


def test_a_page_that_is_named_loosely_answers_with_the_page_that_names_it(served) -> None:
    """Another page's header names the jetty without brackets and in other letters, and a line of a third names the
    mooring as its last link. No edge leads there. Catches an answer that leaves out which pages relate to the page
    (`relations::loosely`), and one that takes the first link of the line (`stated::in_prose`)."""
    vault = served["family"]
    assert {at: told for at, told in vault["told"].items() if at[1] in (0, 1, 5) and at[0] == "chosen"} == {}
    assert _of(vault, "chosen", "python_made")[0] is None
    assert _of(vault, "chosen", "says", "python")[:2] == ["saved"] * 2
    named = json.dumps(_contract(vault["python"]["chosen", 0])["relation_disposition"])
    assert "lone JETTY" in named


def test_a_relation_of_the_vault_in_plain_words_is_no_missing_relation(served) -> None:
    """A page says `- moored_by [[Harbor tide log]]`, a relation that only this vault has. Catches an engine that reads
    over it and tells the person that the page has no typed relation (`own_relations` in `stated::in_prose`)."""
    vault = served["sound"]
    assert _of(vault, "chosen", "says", "python")[2] == "saved"
    assert ("chosen", 2) not in vault["told"]
    assert "Harbor tide log" in json.dumps(_contract(vault["python"]["chosen", 2])["relation_disposition"]["qualifying_facts"])


def test_the_reminder_after_a_pause_names_the_pages_that_the_engine_wrote(served) -> None:
    """Catches a reminder that lists no page, or another one, because the engine did not say which page it had written
    (`page_ref` in `note::intents`)."""
    for vault in served.values():
        listed = [side.get("reply", {}).get("diagnostics", {}).get("capture_sweep", {}).get("written_recently")
                  for side in (vault["python"]["chosen", 5], vault["engine"]["chosen", 5])]
        assert listed[0]
        assert listed[0] == listed[1]
        assert {at for at in vault["told"] if at[0] == "chosen"} == set()


def test_each_answer_has_the_warning_of_the_registry(served) -> None:
    """The vault's own relation has a family that Python does not know, of which each answer warns. Catches an engine that
    saves without the warning (`terminal::findings`)."""
    vault = served["family"]
    for side in ("python", "engine"):
        assert [found["code"] for found in _contract(vault[side]["chosen", 0])["warnings"]] == ["family_mismatch"]


def main(given: list[str]) -> int:
    """A twin of the service, in a process of its own."""
    from read_conformance import fixtures
    from write_conformance import child
    from write_conformance.cases import BY_ID

    fixtures.steps = small_vault
    child._QUIET_LOOKS = 3  # of the five that the fixture's many pages need; a step still ends when the store owes nothing
    BY_ID.update({case.id: case for case in cases(_plan())})
    return child.main(given)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

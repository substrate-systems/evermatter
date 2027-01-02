"""What a remark stores through the save core, what crosses to the core, and what the daily audit makes of it.

Most tests fail after a small change of the code that the suites around it let pass, and one compares random calls. The
served runs need the engine that
``EVERMATTER_READ_ENGINE_BINARY`` names: ``PYTHONPATH=src:tests:benchmarks pytest native/test_observation_save_audit.py``.

``OBSERVATION_SEEDS=5,6 OBSERVATION_STEPS=60`` makes the run of the generator longer. Run as a program, the file is the child of the
oracle that serves its cases.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import sys
import threading
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "benchmarks"), str(ROOT / "tests")]

from write_conformance import between, cli, served  # noqa: E402
from write_conformance.cases import BY_ID, READ, SAVED, TIDE, Case, Edit, Step  # noqa: E402

from evermatter import save_audit  # noqa: E402

pytestmark = pytest.mark.timeout(900)
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")

WHY = "An invented remark that stands alone."
SECTION = "\n## Observations\n- [finding] One bell #harbor\n"


def written(*edits: Edit) -> Step:
    """Another writer's commit before the next call."""
    def arguments(_replies: Any) -> dict[str, Any]:
        between.before(Path(os.environ["EVERMATTER_VAULT_PATH"]), edits)
        return {"page": TIDE}

    return Step("read_page", arguments, READ)


def page(number: int, title: str, body: str, *, front: str = "", name: str | None = None, heading: bool = True) -> Edit:
    head = f"---\ntype: insight\ntitle: {title}\nevermatter_id: 00000000-0000-4000-9000-{number:012x}\n{front}---\n"
    return Edit(name or title, None, head + (f"# {title}\n\n" if heading else "") + body)


def remark(note: str, text: str, expect: str = SAVED, *, meanwhile: Sequence[Edit] = (), **options: Any) -> Step:
    return Step("add_observation", {"note": note, "category": "finding", "text": text, "unlinked_reason": WHY, **options},
                expect, False, meanwhile)


# --- the calls that each notice one change of the engine ----------------------------------------------------------

#: A number with the shape and the check digit of the shortest card. It belongs to nobody and is put together here.
PLATE = "3600000" + "0000008"

AIMED = Case("add_observation/review_aimed", (
    written(
        page(0xA1, "Tailed quay", "Body.\n" + SECTION, front="tags: [oak]\n\n\n"),
        page(0xA2, "Double quay", "Text.\n" + SECTION + "\n## Other\n\nx\n" + SECTION.replace("One", "Two")),
        page(0xA3, "Citing quay", "See [[Anchored quay#^oak-line]] there.\n" + SECTION),
        page(0xA4, "Anchored quay", "Body.\n" + SECTION),
        page(0xA5, "Oak twin", "First.\n" + SECTION), page(0xA6, "Oak twin", "Second.\n" + SECTION, name="Later oak twin"),
        page(0xA7, "Plain quay", "Body.\n" + SECTION)),
    remark("Tailed quay", "A tailed bell"),
    remark("Double quay", "A double bell", "AMBIGUOUS_OBSERVATIONS_SECTION"),
    remark("Anchored quay", "The oak bends", anchor="oak-line"),
    Step("read_page", {"page": "Citing quay"}, READ),
    remark("Oak twin", "Which one of them", "AMBIGUOUS_REFERENCE"),
    remark("Plain quay", f"The plate reads {PLATE}"),
    remark("Plain quay", "The Fogbell Union rang",
           meanwhile=(Edit("Marlowe Tide Cooperative", "Marlowe Co-op", "Fogbell Union"),)),
    Step("read_page", {"page": "Plain quay"}, READ),
))
#: Who makes each save: None is the core, and a reason is the one for which it hands the call back.
AIMED_MADE = [None, "page_unported", None, "name_unresolved", "args_unported", "registry_skew"]


# --- random pages and random calls --------------------------------------------------------------------------------

WORDS = ("violet anvil", "oak ladder", "tin kettle", "moss path", "copper hinge", "willow bank", "brass rail", "slate roof",
         "heron pool", "linen sail")


class Draw:
    """Pages, calls and edits of a second writer, all from one seed."""

    def __init__(self, seed: int) -> None:
        self.random, self.seed, self.number = random.Random(seed), seed, 0
        #: Whether each page that was ever written still stands under its title.
        self.stands: dict[str, bool] = {}

    def one(self, choices: Sequence[Any]) -> Any:
        return self.random.choice(choices)

    def chance(self, share: float) -> bool:
        return self.random.random() < share

    def names(self) -> list[str]:
        return [title for title, stands in self.stands.items() if stands] or [TIDE]

    def text(self) -> str:
        said = " ".join(self.one(WORDS) for _ in range(self.random.randint(1, 3)))
        ends = [""] * 9 + [
            f" by [[{self.one(self.names())}]]", f" by [[{self.one(self.names())}]]", f" by [[{self.one(self.names())}#Observations|there]]",
            " by [[Unbuilt mill]]", " caf\u00e9", " cafe\u0301", " `code [[x]]` **b**", " #oak", " #tin/kettle", " #\u00dcber",
            " (moss path)", "  ", " ^", "\u00a0", "\t|", "\u200b", " | cell", " <!-- note -->"]
        return self.one(["", "", "", "", "", "", "- "]) + said + self.one(ends)

    def line(self) -> str:
        return f"- [{self.one(['finding', 'decision', 'Fact', 'rule'])}] {self.text()}" + self.one(
            ["", " #harbor", " (spring)", f" ^b{self.random.randint(1, 999)}"])

    def block(self) -> str:
        section = self.one(["## Observations"] * 6 + ["## observations", "## Observations ##", "### Observations", "## Findings"])
        lines = "\n".join(self.line() for _ in range(self.random.randint(0, 3)))
        return self.one([
            f"Some {self.text()}.", f"{section}\n{self.one(['', chr(10)])}{lines}", f"{section}\n{lines}",
            f"| a | b |\n|---|---|\n| {self.one(WORDS)} | 2 |", "```\n## Observations\n- [finding] fenced\n" + self.one(["```", "```", "~~~"]),
            "> ## Observations\n> - [finding] quoted", "<!-- hidden\n## Observations\n" + self.one(["-->", "-->", ""]),
            f"## {self.one(['Next', 'Log'])}\n\n- x {self.text()}", "---", "1. one\n2. two\n   - deep", "$$\nx\n$$", "Setext\n---",
            f"## Relations\n- {self.one(['supports', 'refines'])} [[{self.one(self.names())}]]"])

    def front(self) -> str:
        fields = [
            (.5, ["updated: 2020-01-01\n", "updated: '2020-01-01'\n", "updated: 2020-01-01 # by hand\n"]),
            (.4, ["tags: [oak, tin]\n", "tags:\n  - oak\n", "tags: []\n"]), (.15, [f"aliases: [{self.one(WORDS)} twin]\n"]),
            (.15, ["status: active\n", "status: draft\n", "status: superseded\n"]), (.15, ["project: lighthouse\n", "project: harbor\n"]),
            (.08, ["# only a comment\n", "until: 2020-01-01\n", "\n\n"])]
        return "".join(self.one(forms) for share, forms in fields if self.chance(share))

    def page(self) -> Edit:
        self.number += 1
        title = f"{self.one(WORDS).capitalize()} {self.seed}-{self.number}"
        body = "\n\n".join(["Steady line.", *(self.block() for _ in range(self.random.randint(0, 5)))]) + self.one(["", "\n", "\n\n\n"])
        made = page((self.seed << 16) + self.number, title, body, front=self.front(), heading=self.chance(.85))
        self.stands[title] = True
        return made._replace(new=made.new.replace("\n", "\r\n")) if self.chance(.08) else made

    def other(self) -> Edit:
        """The second writer makes, edits, moves or removes a page."""
        what, standing = self.random.random(), [name for name in self.names() if name != TIDE]
        if what < .35 or len(standing) < 4:
            return self.page()
        name = self.one(standing)
        if what < .75:
            return Edit(name, "Steady line.", "Steady line." + self.one([f" More {self.text()}", f" [[{self.one(self.names())}]]", " \u00e9"]))
        self.stands[name] = False
        if what >= .88:
            return Edit(name)
        self.number += 1
        moved = f"{self.one(WORDS).capitalize()} moved {self.seed}-{self.number}"
        self.stands[moved] = True
        return Edit(name, "Steady line.", "Steady line.", moved)

    def call(self) -> Step:
        gone = [name for name, stands in self.stands.items() if not stands]
        note = self.one(self.names() if self.chance(.92) else [TIDE, *gone])
        said: dict[str, Any] = {
            "note": self.one([note] * 10 + [note.upper(), f"{note}.md"]), "text": self.text(),
            "category": self.one(["finding", "decision", "Fact", "rule", ["finding", "decision"], ["odd key", "finding"]])}
        if self.chance(.3):
            said["tags"] = self.random.sample(["oak", "tin", "\u00dcber", "a/b"], self.random.randint(0, 2))
        if self.chance(.25):
            said["context"] = self.one([*WORDS, "a (b)"])
        if self.chance(.35):
            said["kind"] = self.one(["hypothesis", "claim", "decision", "risk"])
            for share, key, values in [
                (.5, "verdict", ["refuted", "confirmed", "inconclusive", "Qualified", "abandoned"]), (.4, "as_of", ["2026-02-01", "2026-03-10"]),
                (.3, "until", ["2026-04-01", "2026-03-11"]), (.3, "check_by", ["2026-05-01"])]:
                if self.chance(share):
                    said[key] = self.one(values)
        if self.chance(.12):
            said["anchor"] = f"{self.one(['oak', 'Tin'])}-{self.random.randint(1, 40)}"
        if self.chance(.06):
            said["links"] = [{"relation": self.one(["supports", "derived_from", "refines"]), "page": self.one(self.names())}]
        else:
            said["unlinked_reason"] = WHY
        between_plan_and_commit: tuple[Edit, ...] = ()
        if self.chance(.25):
            is_own = self.stands.get(note) and self.chance(.5)
            between_plan_and_commit = (
                Edit(note, "Steady line.", f"Steady line. {self.text()}") if is_own else self.other(),)
        return Step("add_observation", said, SAVED, False, between_plan_and_commit)


def random_case(seed: int, steps: int) -> Case:
    draw = Draw(seed)
    made = [written(*(draw.page() for _ in range(6)))]
    while len(made) < steps:
        made.append(draw.call() if draw.chance(.85) else written(draw.other()))
    return Case(f"add_observation/review_random_{seed}_{steps}", tuple(made))


# --- serving them -------------------------------------------------------------------------------------------------


def case_of(name: str) -> Case:
    return AIMED if name == AIMED.id else random_case(*map(int, name.split("_")[-2:]))


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """Where the runs of each layout work, one after the other at one path, with the vault that the first of them built."""
    return {layout: tmp_path_factory.mktemp(layout) for layout in ("root", "nested")}


def serve(cases: Sequence[Case], layout: str, built: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> cli.Run:
    """Serve the cases by Python and by the core, as `write_conformance --candidate served` does with its own."""
    out, kept = built[layout] / "out", built[layout] / "kept"

    def child(arguments: list[str], log: Path, seed: str, seconds: int = cli.CHILD_SECONDS) -> None:
        is_build = "--build" in arguments
        if is_build and kept.exists():
            shutil.copytree(kept, out / "run", symlinks=True)
            return
        with log.open("w", encoding="utf-8") as told:
            ended = subprocess.run(  # noqa: S603 - this file, with the oracle's own arguments
                [sys.executable, __file__, *arguments], env={**os.environ, "PYTHONHASHSEED": seed}, stdout=told, stderr=told,
                timeout=seconds, check=False)
        assert ended.returncode == 0, "\n".join(log.read_text(encoding="utf-8").splitlines()[-25:])
        if is_build:
            shutil.copytree(out / "run", kept, symlinks=True)

    monkeypatch.setattr(cli, "_child", child)
    for case in cases:
        monkeypatch.setitem(BY_ID, case.id, case)
    out.mkdir(exist_ok=True)
    return cli.run_fixture("open", layout, [case.id for case in cases], cli.SERVED, out)


def differences(run: cli.Run) -> list[str]:
    """What the two twins do not share. A random call that Python refuses is an answer to compare, and no fault."""
    return [f"{step.at.case}#{step.at.step} {diff.cls}: {diff.example}" for step in run.steps for diff in step.diffs] + [
        told for told in run.broken if "expected 'saved', python answered" not in told]


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
def test_a_remark_goes_where_python_puts_it_or_is_handed_back(layout: str, built, monkeypatch) -> None:
    """Catches four changes of the engine that no other suite noticed: a card number of fourteen digits that it stores as
    it came, a remark in the first of two sections, blank lines of a header that it keeps, and a title of two pages that
    names one of them. Beside them, two that the oracle's own cases notice: a link to `^oak-line` that still leads nowhere
    after the remark with that name is saved, and a commit by names of organizations that changed after they were read."""
    run = serve([AIMED], layout, built, monkeypatch)
    made = [step.python_made for step in run.steps if step.tool == "add_observation"]
    assert (differences(run), run.broken) == ([], [])
    assert [None if reason is None else reason.split()[-1] for reason in made] == AIMED_MADE
    assert run.audit["state"] in save_audit.SOUND, run.audit


@needs_engine
def test_random_remarks_are_stored_as_python_stores_them(built, monkeypatch) -> None:
    """Random pages, calls and edits of a second writer, by both writers: every row, file and field of the reply is equal.
    Fails, too, when the core made too few saves for the run to mean anything."""
    steps = int(os.environ.get("OBSERVATION_STEPS", "9"))
    layout, made = os.environ.get("REVIEW_LAYOUT", "root"), Counter[str]()
    for seed in map(int, os.environ.get("OBSERVATION_SEEDS", "22").split(",")):
        run = serve([random_case(seed, steps)], layout, built, monkeypatch)
        made.update(run.commits)
        print(json.dumps({"seed": seed, "layout": layout, "commits": dict(run.commits), "audit": run.audit["state"]}), flush=True)
        assert not (found := differences(run)), "\n".join(found[:40])
        assert run.audit["state"] in save_audit.SOUND, run.audit
    assert made["core"] >= max(2, steps // 10), made


# --- the daily audit ----------------------------------------------------------------------------------------------

if __name__ != "__main__":
    from test_managed_collections_migration import coordinator_url  # noqa: F401
    from test_save_audit import ALPHA, audited, body, commit, core_save, spoil
    from test_vault_store_migration import vault  # noqa: F401
    from test_vault_store_read_write import rows, stored, writer  # noqa: F401

    from evermatter import (
        init,
        kbdir,
        public_surface,
        save_audit,
        save_protocol,
        save_route,
        save_settle,
    )
    from evermatter.collection_store import connection
    from evermatter.vault_store import derivation


@pytest.fixture(autouse=True)
def nested(monkeypatch: pytest.MonkeyPatch) -> None:
    """The migrated vault of the audit's tests has a knowledge folder, as `tests/conftest.py` gives it."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED)


def test_a_page_with_a_line_separator_leaves_a_journal_that_the_audit_reads(stored, writer):  # noqa: F811
    """Catches a save of a page with a U+2028, U+2029 or U+0085, as pasted text often has, that no audit can prove: the owner
    reads `incomplete` with `journal_unreadable` each day, although the save and its journal are sound."""
    core_save(stored, writer, "add_observation", ALPHA, body("Alpha", "The keeper\u2028logs the tide."))
    token = core_save(stored, writer, "add_observation", ALPHA, body("Alpha", "The keeper logs the wind."))
    derivation.drain(stored, writer)
    journal = connection.store_path(stored).with_name(save_audit.JOURNAL_DIRNAME) / f"{token}.jsonl"
    lines = [json.loads(line) for line in journal.read_text("utf-8").split("\n") if line]
    # As the core writes it: `serde_json` escapes only quotes, backslashes and the characters below U+0020.
    journal.write_text("".join(f"{json.dumps(line, ensure_ascii=False)}\n" for line in lines), encoding="utf-8")
    made = audited(stored)
    assert (made["saves_unread"], made["no_journal"]) == ({}, None)
    assert made["state"] in save_audit.SOUND


def test_the_audit_sees_header_fields_that_are_not_the_ones_of_the_page(stored, writer):  # noqa: F811
    """Catches a core that stores the right bytes and wrong header fields beside them: every list, filter and export then
    reads the status, the dates or the tags of the page wrongly, a replaced page as a current one among them."""
    core_save(stored, writer, "add_observation", ALPHA, body("Alpha", "The keeper logs the tide."))
    derivation.drain(stored, writer)
    assert audited(stored)["state"] in save_audit.SOUND
    spoil(writer, ("UPDATE store_pages SET frontmatter_json = '{\"title\": \"Alpha\", \"status\": \"superseded\"}' WHERE path = ?", (ALPHA,)))
    assert audited(stored)["state"] == save_audit.DIFFERENT


def test_the_audit_sees_a_save_that_went_over_another_ones_text(stored, writer):  # noqa: F811
    """Catches a core that replaces a page as it was before somebody else's save, so that this save is lost. Only the
    journal shows it: it kept an older page than the one that stood. No test noticed when `save_audit_child._revision` no
    longer compared the two."""
    commit(writer, "an earlier save", ALPHA, body("Alpha", "The keeper logs the tide."))
    older = rows(stored, "SELECT path, revision, sha256, CAST(body AS TEXT) FROM store_pages WHERE path = ?", ALPHA)[0]
    commit(writer, "a save that is lost", ALPHA, body("Alpha", "The keeper logs the tide. The mate logs the wind."))
    token = core_save(stored, writer, "add_observation", ALPHA, body("Alpha", "The keeper logs the tide. A bell rang."))
    derivation.drain(stored, writer)
    assert audited(stored)["state"] in save_audit.SOUND
    journal = connection.store_path(stored).with_name(save_audit.JOURNAL_DIRNAME) / f"{token}.jsonl"
    request = journal.read_text("utf-8").split("\n")[0]
    journal.write_text(f"{request}\n{json.dumps(dict(zip(('path', 'revision', 'sha256', 'body'), older, strict=True)))}\n", "utf-8")
    made = audited(stored)
    assert (made["state"], made["commands"]["add_observation"]["text"]["classes"]) == (save_audit.DIFFERENT, {"unproved": 1})


# --- the route ----------------------------------------------------------------------------------------------------


@pytest.fixture
def route(monkeypatch: pytest.MonkeyPatch) -> save_route.Route:
    """A route without its core, whose wait for the core to answer again never ends."""
    made = object.__new__(save_route.Route)
    made._hearing, made._silent, made._resting = threading.Lock(), 0, False
    monkeypatch.setattr(save_route.Route, "_await_core", lambda _self: None)
    return made


def test_a_core_that_answers_between_two_time_outs_is_not_called_silent(route) -> None:
    """Catches a route that takes one slow save in the morning and one in the evening, with a day of prompt refusals between
    them, for two time-outs in a row: the next saves then stay in Python, because of a core that answers."""
    for reason in ("engine_timeout", "page_unported", "name_unresolved", "engine_timeout"):
        route.heard(reason)
    assert not route._resting


def test_two_time_outs_in_a_row_end_the_waiting_and_a_save_forgets_one(route, monkeypatch, tmp_path) -> None:
    """Catches a route that never hears of the time-out of a save, only of one of the grant before it, and one that a save
    of the core does not reassure. No test noticed either."""
    replies = iter(["engine_timeout", None, "engine_timeout", "engine_timeout"])
    monkeypatch.setattr(save_route, "_request", lambda *_, **__: (route, {}, mock.Mock(return_value=True)))
    monkeypatch.setattr(save_route.save_door, "follow_saved", lambda _root, reply: reply.terminal)

    def answered(*_: Any) -> save_protocol.SaveReply:
        reason = next(replies)
        return save_protocol.SaveReply(save_protocol.REFUSED if reason else save_protocol.SAVED, reason)

    monkeypatch.setattr(save_route, "_ask", answered)
    manager, resting = SimpleNamespace(idempotency=SimpleNamespace(core_refused=lambda _key: None)), []
    for _ in range(4):
        try:
            save_route._save(manager, tmp_path, "add_observation", {}, save_protocol.new_token(), key="a key", public_key=None)
        except save_route._Passed:
            pass
        resting.append(route._resting)
    assert resting == [False, False, False, True]


def test_a_core_that_answers_half_a_save_makes_no_second_one(monkeypatch, tmp_path) -> None:
    """Catches a route that takes an answer without an outcome for a refusal: the store is asked first, and the save that
    it holds is the answer. Python would else save the remark twice."""
    asked: list[str] = []
    settled = SimpleNamespace(saved=True, left=False, result={"leaf_result": {"title": "Willow bank"}}, intents=[{"wrote": []}])
    monkeypatch.setattr(save_route, "_request", lambda *_, **__: (SimpleNamespace(heard=lambda _reason: None), {}, mock.Mock(return_value=True)))
    monkeypatch.setattr(save_route, "_ask", lambda *_: save_protocol.SaveReply(save_protocol.UNSETTLED, "engine_protocol"))
    monkeypatch.setattr(save_settle, "settle", lambda _root, token, _made: asked.append(token) or settled)
    monkeypatch.setattr(save_route.save_door, "follow_saved", lambda _root, reply: reply.terminal)
    token = save_protocol.new_token()
    made = save_route._save(SimpleNamespace(), tmp_path, "add_observation", {}, token, key="a key", public_key=None)
    assert (made, asked) == (settled.result, [token])


@pytest.mark.parametrize("status", ["refused", "answered"])
def test_a_core_that_denies_a_save_which_stands_is_not_believed(stored, writer, monkeypatch, status) -> None:  # noqa: F811
    """Catches a reply "Not saved" about a save that the store holds. The person then makes it a second time, or gives it up."""
    token = core_save(stored, writer, "add_observation", ALPHA, body("Alpha", "The keeper logs the tide."))
    asked: list[str] = []
    settled = SimpleNamespace(saved=True, left=False, result={"leaf_result": {"title": "Alpha"}}, intents=[{"wrote": [ALPHA]}])
    monkeypatch.setattr(save_route, "_request", lambda *_, **__: (SimpleNamespace(heard=lambda _reason: None), {}, mock.Mock(return_value=True)))
    monkeypatch.setattr(save_route, "_ask", lambda *_: save_protocol.SaveReply(status, "stale_version"))
    monkeypatch.setattr(save_settle, "settle", lambda _root, token, _made: asked.append(token) or settled)
    monkeypatch.setattr(save_route.save_door, "follow_saved", lambda _root, reply: reply.terminal)
    manager = SimpleNamespace(idempotency=SimpleNamespace(core_refused=lambda _key: None))

    def made(of: str) -> dict[str, Any]:
        return save_route._save(manager, stored, "add_observation", {}, of, key="a key", public_key=None)

    assert (made(token), asked) == (settled.result, [token])
    with pytest.raises(save_route._Passed, match="stale_version"):
        made(save_protocol.new_token())
    assert asked == [token], "a refusal of a save that does not stand is settled too"


def test_a_remark_with_links_is_put_to_the_core_in_the_tools_own_words() -> None:
    """Catches a route that spells a link as `kind` and `target`, where the tool and the core say `relation` and `page`: the
    core then refuses every remark that links a page, whatever the page is."""
    surface = public_surface.public_surface()
    said = {"note": "Willow bank", "category": "finding", "text": "The oak bends", "kind": "hypothesis",
            "links": [{"relation": "supports", "page": "Heron pool"}]}
    command, leaf = surface.tools["add_observation"].translate(said, public_surface._CONTEXT)
    assert surface.spell(command, leaf) == ("add_observation", said)


@pytest.mark.parametrize("links", [[{"relation": "supports", "page": "Heron pool"}], []], ids=["some", "none"])
@pytest.mark.parametrize("more", [{}, {"preview": True}], ids=["saved", "preview"])
def test_a_claim_edited_with_its_links_is_put_to_the_core_in_the_tools_own_words(
    links: list[dict[str, str]], more: dict[str, bool],
) -> None:
    """Catches a route of `edit_note` without a word for the links: Python then makes each such edit itself, and the core never
    gets one."""
    surface = public_surface.public_surface()
    said = {"note": "Willow bank", "action": "edit_observation", "observation": "oak", "text": "The oak bends", "links": links,
            "why": "An invented change.", **more}
    command, leaf = surface.tools["edit_note"].translate(said, public_surface._CONTEXT)
    assert surface.spell(command, leaf) == ("edit_note", said)


if __name__ == "__main__":
    from write_conformance import child as oracle

    names = [value for flag, value in zip(sys.argv, sys.argv[1:], strict=False) if flag == "--case"]
    BY_ID.update({name: case_of(name) for name in names})
    raise SystemExit(oracle.main(sys.argv[1:]))

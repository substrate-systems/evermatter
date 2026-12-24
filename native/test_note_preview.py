"""The engine previews an observation as Python does: the same reply to the byte, a token that the other one takes, and
nothing stored.

No preview reaches `save_route.run`, because the service serves it as a read. So the twins of the write oracle run here
with a door of this file: where Python's own preview would begin, the engine gets the frame that the route would send.
Its whole reply goes on through Python's door, and a later step shows the token to a save of either writer.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_note_preview.py``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools
import hashlib
import json
import os
import pickle
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "benchmarks"))

from write_conformance import cli, served  # noqa: E402
from write_conformance.cases import (  # noqa: E402
    _LONG,
    _ROSTER,
    _TIDE,
    GOVERNED,
    READ,
    SAVED,
    Case,
    Edit,
    Step,
    _page,
)
from write_conformance.cases_preview import (  # noqa: E402
    CASES,
    _asked,
    _both,
    _saved,
    _token,
    _unit,
)
from write_conformance.histories import ANOTHER  # noqa: E402

#: Who makes the previews and who the saves of the second twin: ``engine`` or ``python``. The first twin is Python's.
PREVIEWS, SAVES = "NOTE_PREVIEW_BY", "NOTE_PREVIEW_SAVED_BY"
#: Where the vault keeps its pages.
LAYOUT = "NOTE_PREVIEW_LAYOUT"
#: The step, as ``case#number``, during which a policy comes, and the one that ends a day.
POLICY, MIDNIGHT = "NOTE_PREVIEW_POLICY_AT", "NOTE_PREVIEW_MIDNIGHT_AT"
SCOPE = """governance_version: 1
id: 01ARZ3NDEKTSV4RRFFQ69G5FC0
name: The invented boathouse
paths: ["Boathouse/**"]
"""


# -- the cases of this file --------------------------------------------------------------------------------------------


def _other(*edits: Edit) -> Step:
    """Another writer's commit between two steps."""
    return Step(ANOTHER, {}, READ, meanwhile=edits)


def _looked(note: str, text: str = "The oar is ash", expect: str = READ, *, external: bool = False, **more: Any) -> Step:
    return Step("add_observation", {**_asked(note, text, **more), "preview": True}, expect, external)


def _changed(at: int, note: str, words: str, action: str = "edit_observation", field: str = "observation", expect: str = READ, **more: Any) -> Step:
    return Step("edit_note", lambda replies: {
        "note": note, "action": action, "why": "An invented correction.", field: _unit(at, words)(replies),
        "unlinked_reason": "It stands alone.", "preview": True, "detail": "full", **more}, expect)


def _raw(title: str, text: str) -> Edit:
    return Edit(title, None, text)


def _head(number: int, *lines: str, title: str = "A shed") -> str:
    front = "".join(f"{line}\n" for line in lines)
    return f"---\ntype: insight\ntitle: {title}\nevermatter_id: 00000000-0000-4000-8000-{number:012x}\n{front}---\n"


#: Python refuses the step, with any code: both twins say the same then.
_ERROR = "any"
_SHED = "# A shed\n\nOars stand here.\n\n## Observations\n- [finding] One oar is split #oar ^split\n"
_BENCH = "Trestle bench"
_READ_BENCH = Step("read_page", {"page": _BENCH, "part": "units"}, READ)
_FOLDER = {"root": "Insights", "nested": "Knowledge Base/Notes/Insights"}[os.environ.get(LAYOUT, "root")]
_MANIFEST = "_Schema/semantic-activation.yaml"
_ENTRY = "- identity_kind: {}\n  identity: {}\n  path_at_activation: {}\n  source_hash: " + "ab" * 32 + "\n"

#: Each case of this file, with the steps that the engine gives back and the name of each refusal.
OWN: tuple[tuple[Case, dict[int, str]], ...] = (
    # What the port leaves to Python, and what the save leaves to it too.
    (Case("add_observation/preview_refused", (
        _looked(_TIDE, review="an-earlier-one", expect=_ERROR),
        _looked(_TIDE, kind="hypothesis", links=[{"relation": "related", "page": _ROSTER}], expect=_ERROR),
        _looked("No such shed", expect=_ERROR),
        _looked(_TIDE, kind="hypothesis", links=[{"relation": "supports", "page": "No such shed"}], expect=_ERROR),
        _looked(_TIDE, category="???", expect=_ERROR),
        _looked(_TIDE, "An outside hand wrote this", external=True),
    )), {0: "args_unported", 1: "args_unported", 2: "name_unresolved", 3: "name_unresolved", 4: "args_unported", 5: "not_owner"}),
    (Case("add_observation/preview_governed", (_looked(_TIDE), _looked("Dockside mooring checklist")), GOVERNED),
     {0: "governance", 1: "governance"}),
    (Case("edit_note/preview_refused", (
        _other(_page(_BENCH, 0xE001, text="A bench by the pier.\n\n## Hypothesis\n- id: firm\n- category: finding\n- verdict: confirmed\n\nThe bench is firm.")), _READ_BENCH,
        _changed(1, _BENCH, "ice", "supersede_observation", "unit", text="The ice came on time"),
        _changed(1, _BENCH, "firm", "assess_observation", "unit", verdict="refuted"),
        _changed(1, _BENCH, "ice", "remove_observation", expect=_ERROR),
        _changed(1, _BENCH, "ice", text="The ice came early", review="an-earlier-one", expect=_ERROR),
    )), {2: "args_unported", 3: "args_unported", 4: "args_unported", 5: "args_unported"}),
    # Pages that another hand wrote in an unusual form.
    (Case("add_observation/preview_pages", (
        _other(_raw("Shed one", _head(0xE011) + _SHED.rstrip("\n")), _raw("Shed two", _head(0xE012)), _raw("Shed three", ""),
               _raw("Shed five", _head(0xE015, "tags: &a [oar]", "topics: *a") + _SHED),
               _raw("Shed six", _head(0xE016, "tags:", "", "- oar") + _SHED), _raw("Shed seven", (_head(0xE017) + _SHED).replace("\n", "\r\n")),
               _raw("Shed eight", _head(0xE018, "reclassified_from: Insights/Old shed.md") + _SHED), _raw("Shed nine", _SHED)),
        _looked("Shed one"), _looked("Shed two"), _looked("Shed three", expect=_ERROR), _looked("Shed five"),
        _looked("Shed six"), _looked("Shed seven"), _looked("Shed eight"), _looked("Shed nine", expect=_ERROR),
    )), dict.fromkeys((3, 4, 6, 7, 8), "page_unported")),
    # While a header names a key twice, Python previews no page at all, and says which page it is.
    (Case("add_observation/preview_torn", (
        _other(_raw("Shed four", _head(0xE014, "title: Again") + _SHED)),
        _looked("Shed four", expect=_ERROR), _looked(_TIDE, expect=_ERROR), _other(Edit("Shed four", "title: Again\n", "")), _looked(_TIDE),
    )), {1: "page_unported", 2: "page_unported"}),
    # Python reads no page while the manifest of the vault's first pages names a path outside the managed folder.
    (Case("add_observation/preview_manifest", (
        _other(Edit(_MANIFEST, "pages: []\n", "pages:\n" + _ENTRY.format("path_source_hash", "../Oar.md", "../Oar.md"))),
        _looked(_TIDE, expect=_ERROR), _other(Edit(_MANIFEST, "pages:\n" + _ENTRY.format("path_source_hash", "../Oar.md", "../Oar.md"), "pages: []\n")), _looked(_TIDE),
    )), {1: "vault_layout"}),
    # The note was there when the vault took on its contract.
    (Case("add_observation/preview_grandfathered", (
        _other(_page("Old oar shed", 0xE021), _page("Old rope shed", 0xE022), Edit(_MANIFEST, "pages: []\n", (
            "pages:\n" + _ENTRY.format("exomem_id", "00000000-0000-4000-8000-00000000e021", f"{_FOLDER}/Old oar shed.md")
            + _ENTRY.format("path_source_hash", *[f"{_FOLDER}/Old rope shed.md"] * 2)))),
        *_both(1, "Old oar shed", "The oars are ash"), _looked(_TIDE), _looked("Old rope shed"),
    )), {4: "page_unported"}),
    # The page changes between a preview and its save, and a token of another call, a changed one and an older one.
    (Case("add_observation/preview_stale", (
        _other(_page("Oar rack", 0xE031)), _looked("Oar rack"),
        _other(Edit("Oar rack", "Another hand", "A third hand")),
        *(Step("add_observation", lambda replies, make=make: {**_saved("Oar rack", "The oar is ash"), "review": make(replies)}, _ERROR)
          for make in (_token(1), lambda replies: _token(1)(replies)[:-4] + "AAAA", lambda replies: "no-token")),
        _looked("Oar rack"),
        Step("add_observation", lambda replies: {**_saved("Oar rack", "The oar is oak"), "review": _token(6)(replies)}, _ERROR),
        Step("add_observation", lambda replies: {**_saved(_LONG, "The oar is ash"), "review": _token(6)(replies)}, _ERROR),
        Step("add_observation", lambda replies: {**_saved("Oar rack", "The oar is ash"), "review": _token(6)(replies)}, SAVED),
        Step("add_observation", lambda replies: {**_saved("Oar rack", "The oar is ash"), "review": _token(6)(replies)}, _ERROR),
    )), {}),
    # What Python words as an error, and a page that breaks its contract already.
    (Case("add_observation/preview_findings", (
        _other(_raw("Lone oar", _head(0xE041, title="Lone oar") + "# Lone oar\n\nAn oar.\n\n## Observations\n- [finding] It is ash ^one\n- [finding] It is long ^one\n"),
               _page("Spare oar", 0xE042)),
        _looked("Lone oar", expect=_ERROR), _looked("Spare oar", unlinked_reason=None, expect=_ERROR),
    )), {1: "page_unported", 2: "page_unported"}),
)
DAY = Case("add_observation/preview_midnight", _both(0, _TIDE, "The lamp was lit late", kind="hypothesis", verdict="confirmed"))
RULED = Case("add_observation/preview_ruled", (_looked(_TIDE), _looked(_TIDE)))
ALL = (*(case for case, _ in OWN), DAY, RULED)


# -- one twin ----------------------------------------------------------------------------------------------------------


class Kept:
    """What a twin says of each preview: the whole reply, the ids that it drew and, for the engine, why it made none."""

    def __init__(self, out: Path, is_second: bool) -> None:
        self.folder = out.parent / f"previews-{'second' if is_second else 'first'}"
        self.first = out.parent / "previews-first"
        self.folder.mkdir()
        self.by_engine = is_second and os.environ[PREVIEWS] == "engine"
        self.sources: Any = None
        self.core: Any = None
        self.at, self.tool, self.sent = "", "", {}

    def file(self) -> Path:
        return self.folder / f"{self.at.replace('/', '.')}.json"

    def write(self, **said: Any) -> None:
        self.file().write_text(json.dumps(said, ensure_ascii=False), encoding="utf-8")

    def ids(self) -> list[str]:
        """The ids of the same step in the first twin."""
        file = self.first / f"{self.at.replace('/', '.')}.json"
        drawn = json.loads(file.read_text(encoding="utf-8")).get("ids", []) if file.exists() else []
        return [*drawn, *(f"{number:032x}" for number in range(1, 9))]


def everything(kept: Kept) -> dict[str, Any]:
    """Every table of the store, and every file of the vault and of the engine's journal."""
    store = kept.core.core.store
    said: dict[str, Any] = {}
    with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
        for name, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall():
            if not str(sql).upper().startswith("CREATE VIRTUAL"):  # its rows are in tables of its own
                rows = conn.execute(f'SELECT * FROM "{name}"').fetchall()
                said[name] = len(rows), hashlib.sha256(repr(rows).encode()).hexdigest()
    for folder in (kept.core.vault, kept.core.core.private / "journal"):
        for path in sorted(folder.rglob("*")):
            said[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    return said


def ask(kept: Kept, root: Path) -> tuple[Any, str | None]:
    """The engine's answer to the call, or the name of its refusal: what `save_route` would do for a preview."""
    from evermatter import read_engine_client, save_protocol, save_route, writer_lease
    from evermatter.governance import policy
    from evermatter.governance.principal import effective_principal

    held = save_route._route(root)
    # The harness wants a save of each answer, so its client is asked below that wish.
    route = SimpleNamespace(root=root, state=held.state, client=SimpleNamespace(
        save=functools.partial(save_protocol.SaveClient.save, kept.core.core.client)))
    store = held.grant(writer_lease.get_manager())
    digest = read_engine_client.governance_digest(root)
    given = save_protocol.Given.here(request_id="00000000-0000-4000-8000-000000000001", receipt_id=None, idempotency_key=None)
    given.ids[:] = kept.ids()
    frame = {"principal": read_engine_client.principal_frame(root, effective_principal()), "given": given, "store": store,
             "digests": {"governance": digest}, "state": save_route._state(route, kept.tool, call=kept.sent)}

    def confirm(_token: int) -> str:
        raise AssertionError("the engine is about to commit a preview")

    before = everything(kept)
    reply = save_route._ask(route, kept.tool, dict(kept.sent), save_protocol.new_token(), frame, confirm)
    assert everything(kept) == before, "the preview changed the store or a file"
    if reply.status == save_protocol.REFUSED:
        return None, str(reply.reason)
    assert (reply.status, reply.terminal, reply.revision, reply.intents) == (save_protocol.ANSWERED, None, None, [])
    if os.environ.get(POLICY) == kept.at:
        page = policy.governance_root(root) / "scopes" / "boathouse.yaml"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(SCOPE, encoding="utf-8")
    if read_engine_client.governance_digest(root) != digest:
        return None, "conflict"
    return reply.reply, None


def asked_by_owner(kept: Kept, root: Path) -> tuple[Any, str | None]:
    """The same outside a request, for a call that Python refused before it came to the preview."""
    from evermatter import capabilities, command_surface
    from evermatter.governance import principal

    # The texts that the state holds are worded for the tool that is served.
    public: Any = SimpleNamespace(tool_shape="public")
    with principal.library_scope(), capabilities.active_surface(public), command_surface.rendering_scope(kept.tool):
        return ask(kept, root)


def twin(argv: list[str]) -> int:
    """`write_conformance child` with this file's door for the previews."""
    from write_conformance import candidate, child, sources

    if "--out" not in argv:
        return child.main(argv)
    is_second = "--served" in argv
    kept = Kept(Path(argv[argv.index("--out") + 1]), is_second)
    child.BY_ID.update({case.id: case for case in ALL})
    if at := os.environ.get(MIDNIGHT):
        begin_before_midnight(sources, Path(argv[argv.index("--work") + 1]), int(at.partition("#")[2]))

    class Drawn(child.Sources):
        def __enter__(self) -> Any:
            kept.sources = self
            return super().__enter__()

    python = candidate.Python.call

    async def call(self: Any, at: candidate.At, step: Any, arguments: Any) -> Any:
        kept.at, kept.tool, kept.sent, kept.core = f"{at.case}#{at.step}", step.tool, arguments, self
        with (kept.folder / "times.txt").open("a", encoding="utf-8") as times:
            print(kept.at, dt.datetime.now(dt.UTC).isoformat(), file=times)
        outcome = await python(self, at, step, arguments)
        if arguments.get("preview") and not kept.file().exists():  # Python refused it before the preview began
            made, why = await asyncio.to_thread(asked_by_owner, kept, self.vault) if kept.by_engine else (None, None)
            kept.write(error=True, why=why, whole=made and json.dumps(made, ensure_ascii=False))
        return outcome

    def door() -> None:
        from evermatter import observe_memory

        serve = observe_memory.observe_memory

        @functools.wraps(serve)
        def previewed(root: Path, **named: Any) -> Any:
            if not kept.sent.get("preview"):
                return serve(root, **named)
            why = None
            if kept.by_engine:
                made, why = ask(kept, root)
                if made is not None:
                    kept.write(whole=json.dumps(made, ensure_ascii=False), by="engine")
                    return made
            began = len(kept.sources.minted())
            try:
                made = serve(root, **named)
            except Exception:
                kept.write(error=True, why=why)
                raise
            drawn = [(mint.site, mint.value.hex()) for mint in kept.sources.minted()[began:]]
            kept.write(whole=json.dumps(made, ensure_ascii=False), by="python", why=why, sites=drawn,
                       ids=[value for site, value in drawn if len(value) == 32 and not site.startswith((*served._OUTSIDE, "governance."))])
            return made

        observe_memory.observe_memory = previewed

    install, order = served.Served.install, child.Order.install

    def installed(self: Any) -> None:
        install(self)
        if os.environ[SAVES] == "python":
            from evermatter import save_route

            for command in ("add_observation", "edit_note"):
                os.environ[f"{save_route.SETTING_PREFIX}{command.upper()}"] = "off"

    def ordered(self: Any) -> None:
        order(self)
        door()

    with mock.patch.object(child, "Sources", Drawn), mock.patch.object(candidate.Python, "call", call), \
            mock.patch.object(served.Served, "install", installed), mock.patch.object(child.Order, "install", ordered):
        return child.main(argv)


def begin_before_midnight(sources: Any, work: Path, last: int) -> None:
    """Start the clock so that the step ``last`` of the only case is the last one of its day."""
    number = json.loads((work / "steps.json").read_text(encoding="utf-8")) + 1 + last + 1
    sources.START = dt.datetime(2026, 3, 10, 23, 59, 59, 250_000, tzinfo=dt.UTC) - number * sources.STEP


# -- the tests ---------------------------------------------------------------------------------------------------------


pytestmark = [
    pytest.mark.timeout(1500),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]
#: The harness says so of a case whose saves Python made, which is what a run with Python's saves wants.
KEPT = ("Python made every save of it", "the core made no commit", "the engine made none of these saves")


class Ran:
    """What both twins said of each preview, and who made each save of the second one."""

    def __init__(self, out: Path) -> None:
        self.board = json.loads((out / "conformance.json").read_text(encoding="utf-8"))
        self.first, self.second = ({file.stem.replace(".", "/", 1): json.loads(file.read_text(encoding="utf-8"))
                                    for folder in out.rglob(f"previews-{name}") for file in folder.glob("*.json")}
                                   for name in ("first", "second"))
        self.times = dict(line.rsplit(" ", 1) for file in out.rglob("previews-second/times.txt")
                          for line in file.read_text(encoding="utf-8").splitlines())
        self.steps = {f"{step['at'][0]}#{step['at'][1]}": step for file in out.rglob("candidate.pickle")
                      for step in pickle.loads(file.read_bytes())["steps"]}

    def judge(self) -> None:
        """Every row, file and reply is the same in both twins, and so is the whole of each preview, to the byte."""
        assert self.board["different"] == 0, self.board
        assert [line for line in self.board["broken"] if not any(kept in line for kept in KEPT)] == []
        assert self.first.keys() == self.second.keys()
        for at, said in self.first.items():
            assert (self.second[at].get("whole"), self.second[at].get("error")) == (said.get("whole"), said.get("error")), at

    def refused(self, case: str) -> dict[int, str]:
        return {int(at.partition("#")[2]): said["why"] for at, said in self.second.items() if at.startswith(f"{case}#") and said.get("why")}


def _child(arguments: list[str], log: Path, hash_seed: str, seconds: int = 900) -> None:
    """`cli._child` with this file for the child."""
    paths = os.pathsep.join(str(HERE.parent / name) for name in ("src", "tests", "benchmarks", "native"))
    env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": paths}
    with log.open("w", encoding="utf-8") as said:
        done = subprocess.run([sys.executable, __file__, *arguments], env=env, stdout=said, stderr=subprocess.STDOUT,
                              timeout=seconds, check=False)
    if done.returncode:
        raise cli.RunError(f"{log}: " + "\n".join(log.read_text(encoding="utf-8").splitlines()[-40:]))


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    def ran(cases: Any, layout: str, previews: str = "engine", saves: str = "engine", **setting: str) -> Ran:
        for name, value in {PREVIEWS: previews, SAVES: saves, LAYOUT: layout, **setting}.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(cli, "_child", _child)
        monkeypatch.setattr(cli, "CASES", (*CASES, *ALL))
        monkeypatch.setattr(cli, "BY_ID", {case.id: case for case in (*CASES, *ALL)})
        chosen = [part for case in cases for part in ("--case", case.id)]
        assert cli.main(["--candidate", "served", "--layout", layout, "--out", str(tmp_path), *chosen]) != 2, \
            "\n".join(capsys.readouterr())
        return Ran(tmp_path)
    return ran


def _reviewed(case: Case) -> list[str]:
    """The steps of a case that show a token, each of which comes right after its preview."""
    return [f"{case.id}#{at}" for at, step in enumerate(case.steps) if step.expect == SAVED and step.tool in ("add_observation", "edit_note")]


@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize(("previews", "saves"), [("engine", "engine"), ("python", "engine"), ("engine", "python")])
def test_a_preview_and_the_save_with_its_token_are_what_python_makes(run: Any, layout: str, previews: str, saves: str) -> None:
    """Python makes both in the first twin, so the fourth pair is the measure of the other three."""
    cases = CASES if layout == "root" or previews == saves else CASES[-2:]  # its links and its changes
    ran = run(cases, layout, previews, saves)
    ran.judge()
    assert len(ran.second) == sum(len(_reviewed(case)) for case in cases) > 6
    assert {said["by"] for said in ran.second.values()} == {previews}
    assert {ran.steps[at]["python_made"] is None for case in cases for at in _reviewed(case)} == {saves == "engine"}


@pytest.mark.parametrize("own", [OWN[:4], OWN[4:]], ids=["calls", "pages"])
@pytest.mark.parametrize("layout", ["root", "nested"])
def test_the_engine_gives_back_what_it_does_not_preview(run: Any, layout: str, own: Any) -> None:
    ran = run([case for case, _ in own], layout)
    ran.judge()
    assert {case.id: ran.refused(case.id) for case, _ in own} == {case.id: names for case, names in own}
    assert "engine" in {said.get("by") for said in ran.second.values()}


def test_a_save_after_midnight_keeps_the_day_of_its_preview(run: Any) -> None:
    ran = run([DAY], "root", **{MIDNIGHT: f"{DAY.id}#0"})
    ran.judge()
    shown, saved = f"{DAY.id}#0", f"{DAY.id}#1"
    assert (ran.times[shown][:10], ran.times[saved][:10]) == ("2026-03-10", "2026-03-11")
    assert ran.second[shown]["by"] == "engine"
    assert json.loads(ran.second[shown]["whole"])["after_hash"] == ran.steps[saved]["reply"]["after_hash"]


def test_a_policy_that_comes_while_the_preview_runs_takes_the_answer_back(run: Any) -> None:
    ran = run([RULED], "root", **{POLICY: f"{RULED.id}#0"})
    assert ran.refused(RULED.id) == {0: "conflict", 1: "governance"}


if __name__ == "__main__":
    raise SystemExit(twin(sys.argv[1:]))

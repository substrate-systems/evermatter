"""The engine binds a repository or a folder to a project, takes it off and previews both as Python does, or gives it back.

The first tests put calls to the engine's own function and compare the reply and the text of the page with Python's, over
pages that a person could write and pages drawn from a seed. The others run the cases of `write_conformance` in twins.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_schema_binding.py``.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import itertools
import json
import os
import random
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest

HERE = Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent.parent / "benchmarks"))

import write_conformance.cases  # noqa: E402, F401 - first, since it takes the cases of the other module
from test_managed_collections_migration import coordinator_url  # noqa: E402, F401
from test_note_plans import binary  # noqa: E402, F401
from test_read_door_service import result_of, store_mode_service  # noqa: E402
from test_read_engine import built_engine  # noqa: E402, F401
from test_read_page_parity import vault_root  # noqa: E402, F401
from test_save_route import ON, open_every_command  # noqa: E402
from test_save_route import _made as made_by  # noqa: E402
from write_conformance import cases_binding, cli, drawn, served  # noqa: E402

from evermatter import (  # noqa: E402
    commands,
    kbdir,
    mutation_terminal,
    project_binding,
    project_keys,
    save_state_binding,
    save_state_rows,
)
from evermatter.cli_ops import OpError  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402
from evermatter.collection_store.writer import CollectionWriter  # noqa: E402
from evermatter.governance.principal import (  # noqa: E402
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import write  # noqa: E402
from evermatter.vault_store.write import Origin, PagePut, StoreChange  # noqa: E402

COMMAND = "schema_memory"
needs_engine = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
pytestmark = pytest.mark.timeout(1500)

BIND, UNBIND, PREVIEW = "bind-project", "unbind-project", "preview-binding"
OPERATION = {BIND: "schema.bind_project", UNBIND: "schema.unbind_project", PREVIEW: "schema.preview_binding"}
LANTERN, URL = "example.org/tools/lantern", "https://example.org/tools/lantern.git"
USER, FOLDER = "keeper:" + "oar", "/srv/work/my lantern"
KEY = project_binding.parse_target(FOLDER).value
OTHER_KEY = project_binding.parse_target("/srv/work/kite").value


def _page(entry: str, *, before: str = "", after: str = "  shelf:\n    folder: Shelf\n    category: domain\n") -> str:
    return f"# Our projects.\n\nprojects:\n{before}  atlas:\n{entry}{after}"


#: One page for each form of the list, and of what stands around it.
PAGES = {
    "none": _page("    folder: Atlas\n    category: product\n"),
    "none, a comment behind": _page("    folder: Atlas  # the big one\n\n    # more\n\n  # the shelf\n"),
    "none, last entry": _page("    folder: Atlas\n", after=""),
    "none, no line end": _page("    folder: Atlas", after=""),
    "none, no line end, a comment": _page("    folder: Atlas\n    # done", after=""),
    "none, a flow entry behind": _page("    folder: Atlas\n", after="  shelf: {folder: Shelf, category: domain}\n"),
    "none, a list at the end": _page("    folder: Atlas\n    domain: [ops, craft]  # both\n"),
    "none, a list over lines": _page("    folder: Atlas\n    domain: [ops,\n      craft]\n"),
    "empty": _page("    repositories:\n    workspaces:  # none yet\n    folder: Atlas\n"),
    "empty, last": _page("    folder: Atlas\n    workspaces:\n    repositories:", after=""),
    "empty list": _page("    repositories: []\n    workspaces: [ ]  # none\n    folder: Atlas\n"),
    "null": _page("    repositories: ~\n    workspaces: null\n"),
    "one": _page(f"    repositories:\n      - {LANTERN}\n    workspaces:\n      - {KEY}\n    folder: Atlas\n"),
    "one alone": _page(f"    repositories:\n      - {LANTERN}\n    workspaces:\n      - {KEY}\n", after=""),
    "one, no line end": _page(f"    folder: Atlas\n    repositories:\n    - {LANTERN}", after=""),
    "only the list": _page(f"    repositories:\n      - {LANTERN}\n"),
    "several": _page(
        f"    folder: Atlas\n    repositories:\n      # first\n      - example.org/tools/kite  # a kite\n\n      - {URL}  # ours\n"
        f"      # last\n    # behind\n    workspaces:\n      - {OTHER_KEY}\n      - ' {KEY.upper()} '\n"),
    "no deeper than its key": _page(f"    folder: Atlas\n    repositories:\n    - example.org/tools/kite\n    - {LANTERN}\n    category: a\n"),
    "every spelling": _page(
        f"    folder: Atlas\n    repositories:\n      - {URL}\n      - git@example.org:tools/lantern\n      - '{LANTERN}'\n"
        f"      - \"ssh://keeper@Example.org:22/tools/lantern\"\n      - example.org/tools/kite\n"),
    "every spelling alone": _page(f"    folder: Atlas\n    repositories:\n      - {URL}\n      - git@example.org:tools/lantern\n"),
    "flow": _page(f"    folder: Atlas\n    repositories: [{LANTERN}, 'it''s', example.org/tools/kite]  # two\n    workspaces: ['{KEY}']\n"),
    "flow over lines": _page(f"    folder: Atlas\n    repositories: [\n      {URL},  # ours\n      example.org/tools/kite,\n    ]\n"),
    "flow with more": _page("    folder: Atlas\n    repositories: [12, on, 2026-03-06, '12', '# x', 'a: b', 'a # b', \"-\", '-x', ' a', '', '0x1F', '=', '<<', 'a, b', '~']\n"),
    "single": _page(f"    folder: Atlas\n    repositories: {LANTERN}   # one\n    workspaces: {KEY}\n"),
    "single, another": _page("    folder: Atlas\n    repositories: 'https://example.org/tools/kite'\n"),
    "unnamed items": _page("    folder: Atlas\n    repositories:\n      -\n      - 12\n      - notes.d\n"),
    "on two projects": _page(
        f"    folder: Atlas\n    repositories: [{LANTERN}]\n",
        before=f"  beacon:\n    folder: Beacon\n    repositories:\n      - {URL}\n      - example.org/tools/kite\n"),
    "elsewhere": _page("    folder: Atlas\n", before=f"  beacon:\n    folder: Beacon\n    repositories:\n      - {LANTERN}\n    workspaces: [{KEY}]\n"),
    "a domain": _page("    folder: Atlas\n    domain: craft\n"),
    "a blank domain": _page("    folder: Atlas\n    domain: [' ', 12]\n"),
    "a quoted key": _page("    folder: Atlas\n").replace("  atlas:", "  'atlas':").replace("projects:", '"projects":'),
    "far in": _page("        folder: Atlas\n        repositories:\n             - example.org/tools/kite\n"),
    "one space": "projects:\n atlas:\n  folder: Atlas\n",
    "other parts": "filename_style: slug\nnotes: [a, {b: c, d: [e]}]\n" + _page("    folder: Atlas\n") + "more:\n  - x\n  - 'y'\n",
    "other letters": _page("    folder: Höhle 港口  # großes 'Boot'\n"),
    "keys that are no text": _page("    folder: Atlas\n", before="  on: {folder: On}\n  12:\n    folder: Twelve\n  2026-03-06: Day\n  hut: Hut\n  gone:\n"),
}
CRLF = {f"{name}, CRLF": text.replace("\n", "\r\n") for name, text in PAGES.items()}
MIXED = {"mixed line ends": _page("    folder: Atlas\r\n    category: product\n")}

#: The pages that Python reads and the engine leaves to it, or that Python refuses to change.
BACK = {
    "an anchor": _page("    folder: &name Atlas\n"),
    "an alias": _page("    folder: &name Atlas\n    category: *name\n"),
    "a tag": _page("    folder: !!str Atlas\n"),
    "a merge": "base: &base {folder: Atlas}\nprojects:\n  atlas:\n    <<: *base\n",
    "a block scalar": _page("    folder: Atlas\n    about: |\n      a text\n"),
    "a folded scalar": _page("    folder: Atlas\n    about: >-\n      a text\n"),
    "a scalar over two lines": _page("    folder: Atlas\n    about: a text\n      that goes on\n"),
    "a quoted scalar over two lines": _page("    folder: Atlas\n    about: 'a text\n      that goes on'\n"),
    "an escape": _page('    folder: "Atl\\x61s"\n'),
    "a tab": _page("    folder: Atlas\t# big\n"),
    "a document mark": "---\n" + _page("    folder: Atlas\n"),
    "two documents": _page("    folder: Atlas\n") + "---\na: b\n",
    "a directive": "%YAML 1.1\n---\n" + _page("    folder: Atlas\n"),
    "a byte order mark": "\ufeff" + _page("    folder: Atlas\n"),
    "a project twice": _page("    folder: Atlas\n", after=f"  atlas:\n    folder: Other\n    repositories: [{LANTERN}]\n"),
    "a list twice": _page(f"    repositories: [{LANTERN}]\n    folder: Atlas\n    repositories: []\n"),
    "a flow entry": "projects:\n  atlas: {folder: Atlas}\n",
    "flow projects": "projects: {atlas: {folder: Atlas}}\n",
    "a short entry": "projects:\n  atlas: Atlas\n",
    "an empty list at the end": _page("    folder: []\n    category: {}\n"),
    "a list in the list": _page("    folder: Atlas\n    repositories:\n      - - example.org/a/b\n"),
    "a mapping in the list": _page("    folder: Atlas\n    repositories:\n      - url: example.org/a/b\n"),
    "a complex key": _page("    folder: Atlas\n    ? about\n    : text\n"),
    "a vertical line end": _page("    folder: Atlas\u2028\n"),
    "a lone return": _page("    folder: Atlas\r"),
    "other letters in the list": _page("    folder: Atlas\n    repositories: [example.org/\u212aite/a]\n"),
    "no project": "projects:\n",
    "no mapping": "projects: [a]\n",
    "a list for a page": "- a\n",
    "an empty page": "",
    "broken": "projects:\n  atlas: [\n",
    "a bad value elsewhere": _page("    folder: Atlas\n    since: 2026-13-45\n"),
}

#: What each call of a page names.
TARGETS = [
    URL, "git@example.org:tools/lantern.git", LANTERN, f"https://{USER}@example.org:8443/tools/lantern", FOLDER, "D:\\example\\my lantern\\",
]


@pytest.fixture
def owner() -> Iterator[None]:
    with request_scope(owner_principal(surface="mcp")):
        yield


@pytest.fixture
def inputs(vault_root) -> dict[str, Any]:  # noqa: F811
    with closing(sqlite3.connect(f"{connection.store_path(vault_root).as_uri()}?mode=ro", uri=True)) as conn:
        return save_state_rows.state(vault_root, conn)


def _arguments(operation: str, target: Any, project: str | None) -> dict[str, Any]:
    return {**({"project": project} if project is not None else {}), "target": target}


class _Bench:
    """A vault of one page, on which Python and the engine answer the same call."""

    def __init__(self, root: Path, inputs: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.inputs = root, inputs
        self.page = root / project_keys.registry_relpath(root)
        self.page.parent.mkdir(parents=True)
        self._planned: list[Any] = []
        monkeypatch.setattr(project_binding, "apply", lambda _root, plan: self._planned.append(plan))

    def python(self, text: str, operation: str, target: str, project: str | None) -> dict[str, Any]:
        """Python's reply and the text that it writes, or the code of its refusal."""
        self.page.write_bytes(text.encode())
        self._planned.clear()
        try:
            leaf = commands._project_binding_operation(self.root, operation, project=project, target=target, unexpected=())
        except OpError as error:
            return {"error": error.code}
        except Exception as error:  # noqa: BLE001 - a fault of Python's own is a refusal for the engine too
            return {"error": type(error).__name__}
        writes = self._planned[0].writes if self._planned else ()
        return {"answer": leaf, "text": writes[0].content if writes else None}

    @functools.cache  # noqa: B019 - a bench lives for one test
    def stated(self) -> dict[str, Any]:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE TABLE store_pages(path, sha256)")
            return save_state_binding.state(self.root, conn)

    def frame(self, text: str | None, operation: str, target: Any, project: str | None, **more: Any) -> dict[str, Any]:
        stated = {**self.stated(), "sha256": None if text is None else hashlib.sha256(text.encode()).hexdigest()}
        given = {"at_ns": 1_772_787_600_000_000_000, "day": "2026-03-06", "release": "0", "audience": "o", "surface": "mcp",
                 "request_id": "r", "receipt_id": None, "idempotency_key": None, "ids": ["0" * 32], "turn_ns": None}
        return {"args": {"operation": OPERATION[operation], "arguments": _arguments(operation, target, project)},
                "page": self.page.relative_to(self.root).as_posix(), "text": text, "given": given,
                "state": {"inputs": self.inputs, "binding": stated}, **more}


@pytest.fixture
def bench(tmp_path, inputs, owner, monkeypatch) -> _Bench:
    return _Bench(tmp_path / "bench", inputs, monkeypatch)


def _made(binary: str, folder: Path, calls: list[dict[str, Any]]) -> list[Any]:  # noqa: F811
    """What the engine makes of the calls (`src/schema/binding/proof.rs`)."""
    (folder / "calls.json").write_text(json.dumps(calls), encoding="utf-8")
    subprocess.run(  # noqa: S603
        [binary, "--ignored", "--exact", "schema::binding::proof::answer_the_bindings"], check=True, timeout=120,
        env={**os.environ, "EVERMATTER_BINDING_CALLS": str(folder)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return json.loads((folder / "made.json").read_text(encoding="utf-8"))


def _leaf(made: dict[str, Any]) -> dict[str, Any]:
    """The engine's reply without the terminal of a save around it, which has Python's form in the twins below."""
    if "refused" in made or "leaf_result" not in made["answer"]:
        return made
    assert made["answer"]["paths"] == []
    return {**made, "answer": made["answer"]["leaf_result"]}


def _compared(bench: _Bench, binary: str, folder: Path, calls: list[tuple[str, str, str, str | None]]) -> tuple[list[Any], list[Any]]:  # noqa: F811
    theirs = [bench.python(*call) for call in calls]
    ours = [_leaf(made) for made in _made(binary, folder, [bench.frame(*call) for call in calls])]
    wrong = [(call, python, engine) for call, python, engine in zip(calls, theirs, ours, strict=True)
             # As text, since two objects are equal whose fields are in another order.
             if "refused" not in engine and json.dumps(python) != json.dumps(engine)]
    assert not wrong, "\n\n".join(f"{call}\npython {python}\nengine {engine}" for call, python, engine in wrong[:5])
    return theirs, ours


def _calls(text: str, target: str) -> list[tuple[str, str, str, str | None]]:
    return [(text, BIND, target, "atlas"), (text, UNBIND, target, None), (text, PREVIEW, target, "atlas"), (text, PREVIEW, target, None),
            (text, PREVIEW, target, "")]


def test_a_target_is_read_as_python_reads_it(binary, tmp_path):  # noqa: F811
    """A target that the two read apart would list another repository, or give a session the goals of another project."""
    ends = ("tools/lantern", "/tools//lantern/", "tools/lantern.git", "tools/lantern.git/", "tools/Lantern.GIT", "tools", "", ".git", "a/b/c?d=e#f", "a b/c")
    hosts = ("example.org", "Example.ORG", "[fe80::1]", "[fe80::1", "a.b", "quay", "a.b1", "-x.org", ".org", "a..org", "x_y.org")
    texts = [
        *(f"{scheme}{user}{host}{port}/{end}" for scheme in ("https://", "ssh://", "FILE://", "")
          for user in ("", "git@", "k:o@") for host in hosts for port in ("", ":22") for end in ends),
        *(f"{user}{host}:{end}" for user in ("", "git@") for host in (*hosts, "d") for end in ends),
        *(f"{lead}{path}" for lead in ("/", "//", "///", "C:\\", "c:/", "C:", "1:\\", "\\\\", "\\", "./", "~/", "")
          for path in ("", ".", "..", "srv", "srv/../a", "srv\\..\\a\\", "a b/c:d", "a/./b//c/", "../../x", "a#b", "a?b", "ex.org/a", "ex.org/a/b")),
        *(f"{space}/srv/a{space}" for space in ("\n", "\t", "\x1c", "\x85", "\u3000", "\x00", "\x7f")),
        "/srv/höhle", "example.org/höhle/a", "/srv/a\nb",
    ]
    theirs: list[Any] = []
    for text in texts:
        try:
            target = project_binding.parse_target(text)
            theirs.append([target.field, target.value, target.label])
        except project_binding.ProjectBindingError as error:
            theirs.append(error.code)
    ours = _made(binary, tmp_path, [{"parse": text} for text in texts])
    is_back = [isinstance(made, dict) for made in ours]
    assert [(t, p, o) for t, p, o, back in zip(texts, theirs, ours, is_back, strict=True) if not back and p != o] == []
    assert {made["refused"] for made in ours if isinstance(made, dict)} == {"args_unported"}
    # What goes back without a fault of the target: other characters, and the other forms of a Windows path.
    given_back = [text for text, python, back in zip(texts, theirs, is_back, strict=True) if back and isinstance(python, list)]
    assert all(not text.strip().isascii() or not text.strip().isprintable() or text.startswith(("\\\\", "//", "1:")) for text in given_back), given_back
    assert is_back.count(False) > 900


@pytest.mark.parametrize("target", TARGETS)
def test_a_binding_is_answered_and_written_as_python_does_it(target, bench, binary, tmp_path):  # noqa: F811
    pages = {**PAGES, **CRLF, **MIXED}
    named = [(name, call) for name, text in pages.items() for call in _calls(text, target)]
    theirs, ours = _compared(bench, binary, tmp_path, [call for _name, call in named])
    # The engine gives back no page here but one that Python itself refuses to change.
    needless = [(name, call[1:], made) for (name, call), python, made in zip(named, theirs, ours, strict=True)
                if "refused" in made and "error" not in python]
    assert needless == []
    written = Counter(name for (name, _call), made in zip(named, ours, strict=True) if made.get("text") is not None)
    # Two pages are left to the person by Python too: an unbind would leave the entry empty, and a new line would come into the
    # brackets that end it. A page lists one kind of target only, so each kind meets one of them.
    is_folder = project_binding.parse_target(target).field == "workspaces"
    kept = "flow over lines" if is_folder else "only the list"
    assert set(pages) - set(written) == {kept, f"{kept}, CRLF"}
    assert sum(1 for made in ours if made.get("text") is None and "answer" in made) > 2 * len(pages)  # no change, and previews


def test_what_the_engine_does_not_read_for_sure_goes_back(bench, binary, tmp_path):  # noqa: F811
    calls = [call for text in BACK.values() for call in _calls(text, URL)]
    _theirs, ours = _compared(bench, binary, tmp_path, calls)
    made = dict(zip(((name, at) for name in BACK for at in range(5)), ours, strict=True))
    assert {name for (name, at), answer in made.items() if at == 0 and "refused" not in answer} == set()
    assert {answer["refused"] for answer in ours if "refused" in answer} == {"page_unported"}
    # A target that no project lists is taken off nothing, whatever form the entry has.
    assert {name for (name, _at), answer in made.items() if "refused" not in answer} <= {
        "a flow entry", "flow projects", "a short entry", "an empty list at the end", "a list in the list", "a mapping in the list"}


def _drawn(chance: random.Random) -> str:
    """A page of random forms, some of which no reader takes."""
    sound = [LANTERN, URL, "git@example.org:tools/lantern.git", "example.org/tools/kite", "'example.org/tools/oar'", KEY, f'"{KEY}"',
             OTHER_KEY]
    odd = ["on", "12", "~", "''", "a: b", "a #b", "a#b", "x:y", "-", "- a", "{a: b}", "[]", "[a]", "it's", "'it''s'", "@a", "2026-03-06"]
    one = lambda: chance.choice(odd if chance.random() < 0.06 else sound)  # noqa: E731
    gap = lambda: chance.choice(["", "", "", "\n", "  # a note\n", "    # deeper: no\n", "# at the edge\n"])  # noqa: E731
    tail = lambda: chance.choice(["", "", "", " ", "  # said", " #x: y"])  # noqa: E731

    def listed(indent: int) -> str:
        form = chance.randrange(7)
        items = [one() for _ in range(chance.randrange(1, 4))]
        if form == 0:
            return tail() + "\n"
        if form == 1:
            return f" {one()}{tail()}\n"
        if form == 2:
            return f" [{chance.choice([', ', ',', ' , '] ).join(items)}{chance.choice(['', ','])}]{tail()}\n"
        if form == 3:
            return " [\n" + "".join(f"{' ' * chance.randrange(8)}{item},{tail()}\n" for item in items) + f"{' ' * chance.randrange(5)}]\n"
        at = " " * (indent + chance.choice([0, 1, 2, 2, 2, 4]))
        return tail() + "\n" + "".join(f"{gap()}{at}-{' ' * chance.choice([1, 1, 3])}{item}{tail()}\n" for item in items)

    text = chance.choice(["", "# ours\n", "filename_style: slug\n"]) + "projects:" + tail() + "\n"
    step = chance.choice([1, 2, 2, 4])
    for project in chance.sample(["atlas", "beacon", "'shelf'", "on"], chance.randrange(1, 4)):
        if chance.random() < 0.1:
            text += f"{' ' * step}{project}: {chance.choice(['Atlas', '{folder: A, repositories: [' + LANTERN + ']}', ''])}\n"
            continue
        text += f"{gap()}{' ' * step}{project}:{tail()}\n"
        inner = 2 * step
        fields = chance.sample(["folder", "category", "domain", "repositories", "workspaces"], chance.randrange(1, 6))
        for field in fields:
            value = listed(inner) if field in ("domain", "repositories", "workspaces") else f" {chance.choice(['Atlas', 'a b', 'Höhle'] * 5 + ['[]'])}{tail()}\n"
            text += f"{gap()}{' ' * inner}{field}:{value}"
    text += gap()
    if chance.random() < 0.2:
        text = text.rstrip("\n")
    return text.replace("\n", "\r\n") if chance.random() < 0.2 else text


@pytest.mark.parametrize("seed", range(3))
def test_a_drawn_page_is_never_changed_otherwise_than_python_does(seed, bench, binary, tmp_path):  # noqa: F811
    chance = random.Random(20_260_306 + seed)
    calls = []
    for _ in range(500):
        operation = chance.choice([BIND, BIND, UNBIND, UNBIND, PREVIEW])
        project = None if operation == UNBIND else chance.choice(["atlas", "atlas", "beacon", "shelf", "on"])
        calls.append((_drawn(chance), operation, chance.choice(TARGETS), project))
    theirs, ours = _compared(bench, binary, tmp_path, calls)
    assert sum(1 for made in ours if made.get("text") is not None) > 60
    by_python = sum(1 for made in theirs if "error" not in made)
    assert sum(1 for made in ours if "refused" not in made) > 0.75 * by_python


def test_a_long_or_odd_remote_is_quoted_and_never_folded_as_python_writes_it(bench, binary, tmp_path):  # noqa: F811
    flow, block = PAGES["single, another"], PAGES["several"]
    odd = ["https://example.org/a/" + "long-name/" * 40, "https://example.org/a b/c", "https://example.org/a's/c", "https://example.org/a, b/c",
           "https://example.org/a/b: c", "https://example.org/a/[b]", 'https://example.org/"a"/b', "https://example.org/a/@b", "https://example.org/a/-",
           "https://example.org/a/b:", "https://%41/b/c", "https://a/b", "https://{a}/b", "https://-/b", "https://---/b", "https://!a/b"]
    _compared(bench, binary, tmp_path, [call for text in (flow, block, PAGES["none"]) for target in odd for call in _calls(text, target)])


def test_a_topic_carrier_of_the_project_counts_as_its_domain(bench, binary, tmp_path):  # noqa: F811
    from evermatter import topic_carriers

    overlay = topic_carriers.SPEC.overlay(bench.root)
    calls = _calls(PAGES["none"], URL)
    before, _ = _compared(bench, binary, tmp_path, calls)
    overlay.write_text("schema_version: 1\nentries:\n  atlas-topic:\n    attributes: {kind: project, match: atlas, topics: [ops], origin: {ops: reviewed}}\n", "utf-8")
    bench.stated.cache_clear()
    after, ours = _compared(bench, binary, tmp_path, calls)
    assert "No profile is served" in before[0]["answer"]["outcome"] and "No profile" not in after[0]["answer"]["outcome"]
    assert "refused" not in ours[0]
    overlay.write_text("schema_version: 1\nentries: [\n", "utf-8")
    bench.stated.cache_clear()
    [bound, unbound, *_] = _made(binary, tmp_path, [bench.frame(*call) for call in calls])
    assert bound in ({"refused": "page_unported"}, ours[0]) or "text" in bound
    assert unbound["answer"]["changed"] is False


def test_each_refusal_has_its_name_and_comes_before_any_write(bench, binary, tmp_path):  # noqa: F811
    good = PAGES["none"]
    frame = bench.frame(good, BIND, URL, "atlas")
    binding = frame["state"]["binding"]

    def changed(**stated: Any) -> dict[str, Any]:
        return {**frame, "state": {**frame["state"], "binding": {**binding, **stated}}}

    def asked(operation: str = BIND, **arguments: Any) -> dict[str, Any]:
        given = {"operation": OPERATION[operation], "arguments": {"target": URL, **({"project": "atlas"} if operation == BIND else {}), **arguments}}
        return {**frame, "args": given}

    other_file = {**frame, "page": frame["page"].replace("project-keys", "Project-Keys")}
    trail = bench.inputs["trail"]["read_from"][0]
    asks: list[tuple[str, dict[str, Any], str]] = [
        ("TARGET_UNRECOGNISED", asked(target="notes.d/atlas"), "args_unported"),
        ("an empty target", asked(target=""), "args_unported"),
        ("no target", asked(target=None), "args_unported"),
        ("a target of other letters", asked(target="/srv/höhle"), "args_unported"),
        ("PROJECT_UNKNOWN", asked(project="kite"), "args_unported"),
        ("no project", asked(project=None), "args_unported"),
        ("REPOSITORY_LISTED_ELSEWHERE", bench.frame(PAGES["elsewhere"], BIND, URL, "atlas"), "args_unported"),
        ("PROJECT_REGISTRY_MISSING", bench.frame(None, BIND, URL, "atlas"), "page_unported"),
        ("PROJECT_REGISTRY_UNREADABLE", bench.frame(BACK["broken"], BIND, URL, "atlas"), "page_unported"),
        ("PROJECT_ENTRY_SHAPE", bench.frame(BACK["a flow entry"], BIND, URL, "atlas"), "page_unported"),
        ("another argument", asked(subject="contract"), "args_unported"),
        ("a project of an unbind", asked(UNBIND, project="atlas"), "args_unported"),
        ("a caller who sees a part", {**frame, "restricted": True}, "governance"),
        ("an access policy", changed(is_open=False), "governance"),
        ("a registry that changed since", changed(sha256="0" * 64), "registry_skew"),
        ("a registry beside the store", {**changed(sha256=None), "text": None}, "page_unported"),
        ("a file name in other letters", other_file, "page_unported"),
        ("a rule that changed since", {**frame, "changed": f"{trail}topic-carriers.yaml"}, "registry_skew"),
    ]
    made = _made(binary, tmp_path, [call for _name, call, _reason in asks] + [frame])
    assert "text" in made.pop()
    assert {name: each for (name, _call, _reason), each in zip(asks, made, strict=True)} == {
        name: {"refused": reason} for name, _call, reason in asks}


#: The saves of each case that Python makes, by command and the engine's name for the reason. An observation that comes with
#: another writer's change of a registry is Python's too.
_SKEW = "add_observation registry_skew"
KEPT: dict[str, dict[str, int]] = {
    "binding": {_SKEW: 2},
    "binding_no_domain": {},
    "binding_forms": {_SKEW: 4},
    "binding_line_ends": {_SKEW: 2},
    "binding_two_projects": {_SKEW: 3, "schema_memory args_unported": 2},
    # The registry is not the one that the state was read from.
    "binding_meanwhile": {_SKEW: 2, "schema_memory registry_skew": 4},
    "binding_refused": {_SKEW: 4, "schema_memory args_unported": 5, "schema_memory page_unported": 4},
    "binding_governed": {"schema_memory governance": 2},
}


@needs_engine
@pytest.mark.parametrize("layout", ["root", "nested"])
@pytest.mark.parametrize("cases", [("binding", "binding_no_domain", "binding_governed"),
                                   ("binding_forms", "binding_line_ends", "binding_two_projects", "binding_meanwhile", "binding_refused")],
                         ids=["sessions", "forms"])
def test_a_binding_of_the_engine_stores_and_answers_what_python_does(
    cases: tuple[str, ...], layout: str, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    named = [part for case in cases for part in ("--case", f"{COMMAND}/{case}")]
    code = cli.main(["--candidate", "served", *named, "--layout", layout, "--out", str(tmp_path)])
    assert code == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    made = board["layouts"][layout]["commits"]
    by_core = made.pop("core", 0)
    kept: Counter[str] = Counter()
    for case in cases:
        kept.update(KEPT[case])
    assert {by.removeprefix("Python: "): count for by, count in made.items()} == dict(kept)
    assert by_core > 9


def test_every_case_of_a_binding_is_run():
    assert {case.id.partition("/")[2] for case in cases_binding.CASES} == {*KEPT}


# --- the shipped service --------------------------------------------------------------------------

GOALS = "Check the lamp oil before the evening round."
PROFILE = f"---\ntype: profile\nstatus: active\ntopics: [cooking]\n---\n\n# Harbor goals\n\n- [rule] {GOALS} ^oil\n"
REGISTRY = "# Our projects.\nprojects:\n  atlas:\n    folder: Atlas\n    domain: cooking  # what we make\n  shelf:\n    folder: Shelf\n"


@pytest.fixture(scope="module", params=["root", "nested"])
def shipped(request, tmp_path_factory, built_engine) -> Iterator[Any]:  # noqa: F811
    """A managed service whose saves the engine makes, over a vault with a project that has goals."""
    with store_mode_service(tmp_path_factory.mktemp("binding"), built_engine, request.param) as found:
        vault = found.root / "vault"
        pages = [(project_keys.registry_relpath(vault), REGISTRY), (kbdir.managed_join("Notes/Profiles/Harbor goals.md"), PROFILE),
                 (kbdir.managed_join("_Schema/source-taxonomy.yaml"), "schema_version: 1\ndomains:\n  cooking: {label: Cooking}\n")]
        with library_scope(), connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
            write.commit(CollectionWriter(vault, handle), StoreChange(
                Origin.GOVERNED, "an invented start", puts=tuple(PagePut(path, text.encode()) for path, text in pages)))
        open_every_command(found)
        found.running(**ON, EVERMATTER_ACTIVATION_PACKET="maps")
        found.owner, found.registry, found.store = found.token(), pages[0][0], connection.store_path(vault)
        found.log_page = kbdir.managed_join("log.md")  # a test itself reads the layout of an unnamed vault
        yield found


def _saves(service: Any) -> Counter[str]:
    return made_by(service, COMMAND)


_CALLS = itertools.count()


def _said(service: Any, operation: str, target: str, project: str | None = None, key: str | None = None) -> dict[str, Any]:
    call = {"operation": OPERATION[operation], "arguments": _arguments(operation, target, project)}
    # The service answers the same call without a key from the save that it has just made.
    return service.mcp("manage_memory", call, service.owner, key=key or f"call-{next(_CALLS)}")


def _stored(service: Any) -> tuple[str, int]:
    """The registry in the store, and how many commits the store had."""
    with closing(sqlite3.connect(f"{service.store.as_uri()}?mode=ro", uri=True)) as conn:
        [(body,)] = conn.execute("SELECT body FROM store_pages WHERE path = ?", (service.registry,))
        [(changes,)] = conn.execute("SELECT count(*) FROM store_audit WHERE path = ?", (service.registry,))
    return bytes(body).decode(), changes


def _is_told(service: Any, goals: list[str], **session: Any) -> None:
    """Whether a session is told these goals by a turn that says nothing of them. The reply leaves an empty block out."""
    found: list[Any] = []

    def told() -> bool:
        reply = service.mcp("recall_context", {"turn": "Mend the gate of the shed", "max_chars": 2000, "response_detail": "full", **session}, service.owner)
        profiles = reply.get("domain_profiles", {}).get("profiles", [])
        found[:] = [line["text"] for profile in profiles for line in profile["lines"]]
        return reply.get("abstained") is False and found == goals

    try:
        service.until(told, 30)
    except AssertionError as error:
        raise AssertionError((found, goals)) from error


def _by_core(service: Any, target: str) -> None:
    """Bind and unbind until the core makes the save: the first after a start of the worker or the engine may be Python's."""
    def saved() -> bool:
        before = _saves(service)["core"]
        _said(service, BIND, target, "shelf")
        _said(service, UNBIND, target)
        return _saves(service)["core"] == before + 2

    try:
        service.until(saved, 60)
    except AssertionError as error:
        raise AssertionError(f"the saves of this worker by writer: {dict(_saves(service))}") from error


def test_a_session_is_told_the_goals_of_the_project_that_the_engine_bound(shipped):
    """Catches a service that answers from the registry that it read before the engine's save, a bind of the wrong project,
    and a call that changes nothing and still commits."""
    sessions = {"repository": {"repositories": [URL]}, "folder": {"workspace": KEY}}
    targets = {"repository": URL, "folder": FOLDER}
    _by_core(shipped, "example.org/tools/warmth")
    for kind, session in sessions.items():
        _is_told(shipped, [], **session)
        before, made = _stored(shipped), _saves(shipped)
        assert _said(shipped, BIND, targets[kind], "atlas")["applied"] is True
        assert _saves(shipped) - made == {"core": 1}
        _is_told(shipped, [GOALS], **session)
        bound = _stored(shipped)
        assert bound[1] == before[1] + 1

        again = _said(shipped, BIND, targets[kind], "atlas")
        assert (again["changed"], again["applied"], again["projects"]) == (False, False, [])
        assert _saves(shipped) - made == {"core": 1, "answered": 1}
        assert _stored(shipped) == bound, "a bind that changes nothing left a row"

        assert _said(shipped, UNBIND, targets[kind])["projects"] == ["atlas"]
        _is_told(shipped, [], **session)
        assert _stored(shipped) == (before[0], bound[1] + 1)
        assert _said(shipped, UNBIND, targets[kind])["changed"] is False
        assert _saves(shipped) - made == {"core": 2, "answered": 2}


def _until_met(service: Any, fault: str, save: Callable[[int], None]) -> None:
    """Call ``save`` with a new number until one meets the fault. The core may give a save back before that, and Python then makes
    it: nothing failed there, so such a save proves nothing."""
    planted = service.root / "fault"
    for number in range(5):
        made = _saves(service)
        save(number)
        if not planted.exists():
            return
        planted.unlink()  # or a save that leads up to the next one meets it
        print(f"{fault}: Python made save {number}", dict(_saves(service) - made))
    raise AssertionError(f"no save met the fault; the saves of this worker by writer: {dict(_saves(service))}")


@pytest.mark.parametrize("fault", ["gone", "lost", "before", "after"])
def test_a_bind_over_a_crash_is_saved_once_and_answered_the_same(shipped, fault):
    """The engine ends before it reads the save (``gone``) or with its reply unsent (``lost``), or the worker ends right
    before or after the engine's commit. The same call is sent again."""
    target, first, before, worker = "", None, ("", 0), None

    def sent() -> dict[str, Any] | None:
        reply = result_of(shipped.post_mcp("manage_memory", {"operation": OPERATION[BIND], "arguments": {
            "project": "atlas", "target": target}}, shipped.owner, key=f"bind-{target}"))
        found = reply.get("structuredContent", {})
        return found if "outcome" in found or "user_summary" in found and "target" in found else None

    def save(number: int) -> None:
        nonlocal target, first, before, worker
        target = f"example.org/tools/{fault}-{number}"
        _by_core(shipped, "example.org/tools/warmth")
        first, before, worker = None, _stored(shipped), shipped.pid("worker")
        (shipped.root / "fault").write_text(fault)
        with contextlib.suppress(httpx.HTTPError, OSError, KeyError, ValueError, AssertionError):
            first = sent()

    _until_met(shipped, fault, save)
    if fault in ("before", "after"):
        assert first is None
        shipped.until(lambda: shipped.pid("worker") not in (None, worker), 60)
        if fault == "before":
            assert _stored(shipped) == before, "a worker that ended before the commit left something"
    else:
        assert first is not None
    replies: list[dict[str, Any]] = []

    def answered() -> bool:
        with contextlib.suppress(json.JSONDecodeError):  # the door says so in plain words while no worker runs
            replies.extend(filter(None, [sent()]))
        return bool(replies)

    shipped.until(answered, 120)
    said = {name: value for name, value in replies[-1].items() if name != "replayed"}
    assert first is None or said == first
    assert (said["changed"], said["applied"], said["projects"]) == (True, True, ["atlas"])
    text, changes = _stored(shipped)
    assert (text.count(target), changes) == (1, before[1] + 1)


FORMS = "document-forms"


def _saved(service: Any, operation: str, key: str, **arguments: Any) -> dict[str, Any]:
    """What a save of the registry of forms answers. The answer to a save that was settled after a crash holds it in another place."""
    reply = result_of(service.post_mcp("manage_memory", {"operation": f"schema.{operation}", "detail": "full", "arguments": {
        "subject": FORMS, "why": "An invented harbour word.", **arguments}}, service.owner, key=key))
    leaf = mutation_terminal.reply_leaf(reply["structuredContent"]["diagnostics"])
    return {name: value for name, value in leaf.items() if name not in ("replayed", "operational")}


def _forms(service: Any) -> tuple[str | None, int, int, int]:
    """The overlay of the forms in the store, its commits, the versions of it that were ever kept, and the lines that the log has of
    saves of a registry."""
    folder = service.registry.rpartition("/")[0]
    overlay = f"{folder}/{FORMS}.yaml"
    with closing(sqlite3.connect(f"{service.store.as_uri()}?mode=ro", uri=True)) as conn:
        pages = dict(conn.execute("SELECT path, CAST(body AS TEXT) FROM store_pages WHERE path IN (?, ?)", (overlay, service.log_page)))
        ((commits,),) = conn.execute("SELECT count(*) FROM store_audit WHERE path = ?", (overlay,))
        ((kept,),) = conn.execute("SELECT count(*) FROM store_audit WHERE operation = 'write' AND path GLOB ?", (f"{folder}/history/{FORMS}/*",))
    return pages.get(overlay), commits, kept, pages[service.log_page].count("> schema_memory ")


def _known(service: Any) -> tuple[str, dict[str, str]]:
    """The hash of the forms as the service reads them now, and the status of each."""
    asked = {"operation": "schema.inspect", "arguments": {"subject": FORMS, "limit": 200}}
    reply = service.mcp("inspect_memory", asked, service.owner)
    return reply["content_hash"], {entry["key"]: entry["status"] for entry in reply["entries"]}


def _form(key: str, **more: Any) -> dict[str, Any]:
    return {"upsert": {key: {"label": f"An invented {key}", **more}}}


def _forms_by_core(service: Any) -> None:
    """Describe a form anew until the core makes both saves, as `_by_core`. A save that changes nothing is Python's."""
    def saved() -> bool:
        before = _saves(service)["core"]
        for call in (next(_CALLS), next(_CALLS)):
            proposal = _form("warm-chart", description=f"The chart of the invented day {call}.")
            _saved(service, "save", f"warm-{call}", proposal=proposal, expected_hash=_known(service)[0])
        return _saves(service)["core"] == before + 2

    try:
        service.until(saved, 60)
    except AssertionError as error:
        raise AssertionError(f"the saves of this worker by writer: {dict(_saves(service))}") from error


def test_the_service_reads_the_registry_that_the_engine_saved_at_once(shipped):
    """Catches a service that answers from the registry that it read before the engine's save, and then refuses the next save as one
    of an older text: each save here expects the hash that the service names."""
    _forms_by_core(shipped)
    made, start = _saves(shipped), _forms(shipped)
    first = _saved(shipped, "save", "tide-chart", proposal=_form("tide-chart"), expected_hash=_known(shipped)[0])
    text, forms = _known(shipped)
    assert (text, forms["tide-chart"]) == (first["saved"]["content_hash"], "active")
    gone = _saved(shipped, "save", "no-tide-chart", proposal={"remove": ["tide-chart"]}, expected_hash=_known(shipped)[0])
    text, forms = _known(shipped)
    assert (text, forms["tide-chart"]) == (gone["saved"]["content_hash"], "deprecated")
    back = _saved(shipped, "restore", "tide-chart-again", version=gone["saved"]["history"]["version"], expected_hash=_known(shipped)[0])
    text, forms = _known(shipped)
    assert (text, forms["tide-chart"]) == (back["saved"]["content_hash"], "active")
    assert _saves(shipped) - made == {"core": 3}
    assert [now - then for now, then in zip(_forms(shipped)[1:], start[1:], strict=True)] == [3, 3, 3]


@pytest.mark.parametrize("operation", ["save", "restore"])
@pytest.mark.parametrize("fault", ["gone", "lost", "before", "after"])
def test_a_registry_is_saved_once_over_a_crash_and_answered_the_same(shipped, operation, fault):
    """The faults of `test_a_bind_over_a_crash_is_saved_once_and_answered_the_same`, for the registry: a second save would be refused
    as one of an older text, and a person told that a save failed which stands."""
    key, arguments, before, worker = "", {}, _forms(shipped), None
    replies: list[dict[str, Any]] = []

    def answered() -> bool:
        """Whether the service answered the call at last. A client sends it again after a refusal that says so, which a worker
        gives while it still warms up."""
        with contextlib.suppress(httpx.HTTPError, OSError, KeyError, ValueError, AssertionError):
            reply = _saved(shipped, operation, f"{operation}-{key}", **arguments)
            if (reply.get("error") or {}).get("status") != "retryable":
                replies.append(reply)
                return True
        return False

    def save(number: int) -> None:
        nonlocal key, arguments, before, worker
        _forms_by_core(shipped)
        key = f"{fault}-{operation}-{number}"
        if operation == "save":
            arguments = {"proposal": _form(key), "expected_hash": _known(shipped)[0]}
        else:
            _saved(shipped, "save", f"{key}-in", proposal=_form(key), expected_hash=_known(shipped)[0])
            left = _saved(shipped, "save", f"{key}-out", proposal={"remove": [key]}, expected_hash=_known(shipped)[0])
            arguments = {"version": left["saved"]["history"]["version"], "expected_hash": _known(shipped)[0]}
        before, worker = _forms(shipped), shipped.pid("worker")
        replies.clear()
        (shipped.root / "fault").write_text(fault)
        answered()

    _until_met(shipped, fault, save)
    is_answered = bool(replies)
    if fault in ("before", "after"):
        assert not is_answered, replies
        shipped.until(lambda: shipped.pid("worker") not in (None, worker), 60)
        if fault == "before":
            assert _forms(shipped) == before, "a worker that ended before the commit left something"
    if not is_answered:
        shipped.until(answered, 120)
    shipped.until(answered, 120)
    told = [{name: (reply.get(name), replies[0].get(name)) for name in {*reply, *replies[0]} if reply.get(name) != replies[0].get(name)}
            for reply in replies]
    assert not any(told), json.dumps(told, default=str)[:3000]
    text, *counts = _forms(shipped)
    assert (text.count(f"{key}:"), [now - then for now, then in zip(counts, before[1:], strict=True)]) == (1, [1, 1, 1])
    known, forms = _known(shipped)
    assert (known, forms[key]) == (replies[0]["saved"]["content_hash"], "active")


def test_the_drawer_takes_projects_that_python_can_edit_and_each_listed_repository_once():
    """A call that Python refuses, or a second unbind of one repository, would stop a run at night."""
    projects, listed = drawn._registered("""projects:
  atlas:
    folder: Atlas
    repositories: [https://Example.org/tools/lantern.git, "git@example.org:tools/kite.git"]
  beacon: {folder: Beacon, repositories: [example.org/tools/oar]}
  shelf: Shelf
  quay:
    folder: Quay
    repositories:
      - example.org/tools/kite
""")
    assert projects == ["atlas", "quay"]
    assert [project_binding.parse_target(target).value for target in listed] == ["example.org/tools/lantern", "example.org/tools/kite"]
    assert drawn._registered("a: 1\n") == ([], [])

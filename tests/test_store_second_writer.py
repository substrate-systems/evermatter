"""A serving process stays correct when another process commits to its store.

Each case has two arms on one vault. In both, the service answers a round of reads, which fills its caches,
and then a second process commits. In the warm arm that service goes on; in the fresh arm it restarts first.
The two must answer every read alike, save alike and leave the same pages. A cache that cannot follow another
process's commit makes the warm arm differ, and the fresh arm says what the right answer was.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from test_managed_collections_migration import (  # noqa: F401
    OPERATOR,
    OPERATOR_SECRET,
    coordinator_url,
)

pytestmark = pytest.mark.timeout(600)

DRIVER = Path(__file__).with_name("second_writer_process.py")
STANDALONE = "Invented standalone page."


class Process:
    """One role of `second_writer_process.py`, asked over JSON lines."""

    def __init__(self, role: str, root: Path, url: str) -> None:
        self.log = root.parent / f"{role}.log"
        with self.log.open("a") as errors:
            self.child = subprocess.Popen(
                [sys.executable, str(DRIVER), role, str(root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=errors, text=True,
                env={**os.environ, "SECOND_WRITER_COORDINATOR": url, OPERATOR: OPERATOR_SECRET},
            )

    def __enter__(self) -> Process:
        return self

    def __exit__(self, kind: object, *_exc: object) -> None:
        if kind is not None:
            self.child.kill()
        self.child.stdin.close()
        code = self.child.wait(120)
        assert kind is not None or code == 0, self.log.read_text()[-3000:]

    def ask(self, *step: Any) -> Any:
        self.child.stdin.write(json.dumps(step) + "\n")
        self.child.stdin.flush()
        return self.answer()

    def answer(self) -> Any:
        line = self.child.stdout.readline()
        if not line:
            self.child.wait(20)
            raise AssertionError(self.log.read_text()[-3000:])
        return json.loads(line)


def serve(root: Path, url: str) -> Process:
    process = Process("serve", root, url)
    process.answer()
    return process


@dataclass(frozen=True)
class Case:
    """What the second process commits, the reads that this class of commit can make stale, the names that no
    external reply may carry after it, and the next save that this commit decides with the refusal it must get."""

    commits: tuple[tuple, ...]
    reads: tuple[tuple, ...] = ()
    hidden: tuple[str, ...] = ()
    saves: tuple[tuple, ...] = ()
    refusal: str | None = None


def _note(title: str, body: str, links: bool = False, **extra: Any) -> tuple:
    return ("call", "create_note", {"title": title, "type": "insight", "project": "harbor",
                                   **({} if links else {"unlinked_reason": STANDALONE}),
                                   "content": f"{body}\n\n## Observations\n- [finding] {body} #harbor", **extra})


def _edit(note: str, old: str, new: str) -> tuple:
    return ("call", "edit_note", {"note": note, "why": "Invented correction.", "action": "replace_text",
                                 "old_text": old, "new_text": new, "unlinked_reason": STANDALONE})


def _call(operation: str, **arguments: Any) -> tuple:
    return ("call", "manage_memory", {"operation": operation, "arguments": arguments})


def _read(page: str) -> tuple:
    return ("call", "read_page", {"page": page})


def _search(query: str) -> tuple:
    return ("call", "search_memory", {"query": query})


CASES = {
    "page_edit": Case(
        commits=(_edit("Harbor tide log", "Tides were logged", "Zostera tides were logged"),),
        reads=(_search("zostera"),),
        saves=(_edit("Harbor tide log", "Zostera tides", "Zostera spring tides"),),
    ),
    "new_page": Case(
        commits=(_note("Kelp survey", "Kelp was counted along the breakwater."),),
        reads=(_read("Kelp survey"), _search("kelp breakwater")),
        saves=(_note("Kelp survey", "A second page of the same title."),),
    ),
    "tombstone": Case(
        commits=(_call("files.delete", path="Insights/Lighthouse keeper roster.md", confirm=True),),
        reads=(_read("Lighthouse keeper roster"), _search("keeper rota spring")),
        saves=(_note("Lighthouse keeper roster", "The roster was written again."),),
    ),
    "policy": Case(
        commits=(
            ("call", "manage_memory", {"operation": "governance.propose", "arguments": {
                "intent": "Treat the entity pages as confidential for the external audience",
                "documents": {
                    "scopes/entities.yaml": (
                        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC1\nname: Entities\npaths: [\"Entities/**\"]\n"),
                    "rules/entities.yaml": (
                        "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC2\n"
                        "scope_ids: [\"01ARZ3NDEKTSV4RRFFQ69G5FC1\"]\naudience: external\nceiling: 1\n"),
                },
                "selector_paths": ["Entities/**"], "target_ceiling": 1, "duration": "standing",
            }}),
            ("call", "manage_memory", {"operation": "governance.commit", "arguments": {"proposal_id": "$proposal"}}),
        ),
        hidden=("invented cooperative",),
    ),
    "access": Case(
        commits=(("file", "_access.yaml", "excluded:\n  - Entities/Organizations\n"),),
        hidden=("invented cooperative",),
    ),
    "registry": Case(
        commits=(
            ("put", "_Schema/homes.yaml", (
                "schema_version: 1\nentries:\n  boatyard:\n    label: Boatyard\n    description: Invented yard pages.\n"
                "    attributes: {folder: Boatyard, topics: [boatyard]}\n")),
            ("put", "Boatyard/Winch plan.md", (
                "---\ntype: insight\ntitle: Winch plan\nstatus: active\n---\n\n# Winch plan\n\nThe winch is greased.\n")),
        ),
        reads=(_read("Winch plan"), _search("winch greased")),
        hidden=("Winch plan", "greased"),
    ),
    "records": Case(
        commits=(("call", "add_record", {
            "collection": "Harbor deliveries", "item": {"item": "tar", "date": "2026-02-09", "quantity": 1},
            "why": "Invented delivery.",
        }),),
        saves=(("call", "add_record", {
            "collection": "Harbor deliveries", "item": {"item": "tar", "date": "2026-02-09", "quantity": 5},
            "why": "The same invented delivery again.",
        }),),
        refusal="RECORD_ID_CONFLICT",
    ),
    "withheld": Case(
        commits=(_note("Lantern signal code", "Two long flashes ask for the pilot.", type="pattern"),),
        reads=(_read("Lantern signal code"), _search("flashes pilot")),
        hidden=("Lantern signal code", "long flashes"),
    ),
}

ENTITY = "Entities/Organizations/Marlowe Tide Cooperative.md"
#: Reads whose answer needs no derived row, so they are right at once after a commit.
STORED = (
    _read("Harbor tide log"), _read("Lighthouse keeper roster"),
    ("call", "query_records", {"collection": "Harbor deliveries"}),
    ("call", "list_review_items", {}),
)
#: Reads of search, link and recall rows, which follow a commit once they are derived.
DERIVED = (
    _search("harbor tide"), _search("mooring checklist"),
    ("call", "recall_context", {"turn": "What do we know about the harbor tides?"}),
)
#: What the external audience may ask. Two of the names belong to no page before a case commits one.
OUTSIDE = (
    ("outside", "text", {"text": "Compare [[Patterns/Lantern signal code]] and [[Boatyard/Winch plan]] at the berth."}),
    ("outside", "read_memory", {"path": ENTITY}),
    ("outside", "read_memory", {"path": "Patterns/Lantern signal code.md"}),
    ("outside", "read_memory", {"path": "Boatyard/Winch plan.md"}),
    ("outside", "ask_memory", {"query": "cooperative winch flashes", "mode": "keyword"}),
)
#: Saves that every case ends with: one that links to an earlier page and one that repeats nothing.
SAVES = (
    _note("Harbor round-up", "Drawn from [[Harbor tide log]].", links=True),
    ("call", "add_record", {
        "collection": "Harbor deliveries", "item": {"item": "sail", "date": "2026-02-11", "quantity": 3},
        "why": "Invented delivery.",
    }),
)

_VOLATILE = {"served_context_id", "disk_warning", "read_at", "mtime"}
#: A time of day, as an ISO stamp, as the prefix of a file in the trash or as the name of a page's kept version.
_STAMP = re.compile(r"[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?::[0-9]{2}){1,2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})?|(?<=/)[0-9]{6}(?=-)"
                    r"|(?<=/)[0-9]{8}T[0-9]{12}Z-[0-9a-f]{8}(?=\.)")
_MINTED = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|\b(?:[0-9a-f]{64}|[0-9a-f]{32}|[0-9a-f]{24}|[0-9a-f]{16})\b"
    r"|\b[a-z2-7]{7}\.[a-z2-7]{4}\b"
)


def minted(observed: list[tuple[str, Any]]) -> set[str]:
    return set(_MINTED.findall(json.dumps([value for _label, value in observed], ensure_ascii=False)))


def opened(token: Any) -> Any:
    """What recall's opaque ``continuity`` token holds."""
    return json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))) if isinstance(token, str) else token


def canonical(label: str, value: Any, shared: set[str]) -> Any:
    """One answer with its clock values removed, and each id that only this arm minted named by its order in it.

    Both arms start from the same bytes, so an id of the built vault is in both and compares as it is."""
    names: dict[str, str] = {}

    def masked(row: Any) -> str:
        text = _STAMP.sub("<time>", json.dumps(row, ensure_ascii=False))
        return _MINTED.sub(lambda found: found[0] if found[0] in shared else "<id>", text)

    def name(found: re.Match[str]) -> str:
        return found[0] if found[0] in shared else names.setdefault(found[0], f"<id {len(names)}>")

    def walk(value: Any) -> Any:
        if isinstance(value, dict):
            # A save names the summary page only where it wrote the file itself. The service can be first, and `stored` has
            # what the page says.
            return {key: walk(opened(item) if key == "continuity" else
                              [path for path in item if not str(path).endswith("/_summary.md")] if key == "paths" and isinstance(item, list)
                              else item)
                    for key, item in value.items() if key not in _VOLATILE}
        if isinstance(value, list):
            return [walk(item) for item in value]
        return _MINTED.sub(name, _STAMP.sub("<time>", value)) if isinstance(value, str) else value

    if label.startswith("stored:"):
        # Some paths end in a minted id or a time, so the rows are sorted without them.
        value = sorted(value, key=masked)
    return walk(value)


def differences(mine: Any, theirs: Any, at: str = "") -> list[str]:
    """Where two answers part, one line for each value."""
    if isinstance(mine, dict) and isinstance(theirs, dict):
        return [line for key in sorted({*mine, *theirs}) for line in differences(mine.get(key), theirs.get(key), f"{at}.{key}")]
    if isinstance(mine, list) and isinstance(theirs, list) and len(mine) == len(theirs):
        return [line for index, pair in enumerate(zip(mine, theirs, strict=True)) for line in differences(*pair, f"{at}[{index}]")]
    return [] if mine == theirs else [f"    {at}: serving {mine!r:.300} | fresh {theirs!r:.300}"]


def refusal(reply: Any) -> str | None:
    """The code a save was refused with, or None when it landed."""
    error = reply.get("reply", reply).get("error") if isinstance(reply, dict) else None
    return error["code"] if error else None


#: What an answer says when a background pass has not caught up with the store.
BEHIND_PASSES = 20  # an answer that still lags after these is compared as it is
_BEHIND = ("Recent changes may not be searchable yet.", "A schema or access-policy change is still being applied",
           "because the index is not ready", "Memory is re-reading the notes after a change.")


def behind(reply: Any) -> bool:
    """Whether the answer itself says that it lags, so that it claims nothing about the newest commit."""
    return any(sentence in json.dumps(reply, ensure_ascii=False) for sentence in _BEHIND)


def releases(case: Case, observed: list[tuple[str, Any]]) -> list[str]:
    """The external audience's questions whose answer names what the case hides from it."""
    return [label for label, value in observed if '["outside"' in label
            and any(name in json.dumps(value, ensure_ascii=False) for name in case.hidden)]


#: The shipped coordinator over a directory's own database. It remembers the store's newest head, so each arm has its own.
coordinator = contextmanager(coordinator_url.__wrapped__)


@pytest.fixture(scope="module")
def template(tmp_path_factory):
    """One vault and its coordinator, built once through the public door and copied back to their path for every arm."""
    base = tmp_path_factory.mktemp("second-writer")
    root = base / "work"
    root.mkdir()
    with coordinator(root) as url, Process("build", root, url) as process:
        process.answer()
        assert process.ask("settle")
    shutil.copytree(root, base / "template", symlinks=True)
    return root, base / "template"


@contextmanager
def arranged(template) -> Iterator[tuple[Path, str]]:
    """The built vault at its own path again, with a coordinator over it."""
    root, kept = template
    shutil.rmtree(root)
    shutil.copytree(kept, root, symlinks=True)
    with coordinator(root) as url:
        yield root, url


def run(case: Case, template, *, writer: str, restart: bool) -> list[tuple[str, Any]]:
    with arranged(template) as (root, url):
        return arm(case, root, url, writer=writer, restart=restart)


def arm(case: Case, root: Path, url: str, *, writer: str, restart: bool) -> list[tuple[str, Any]]:
    observed: list[tuple[str, Any]] = []
    service = serve(root, url)

    def observe(label: str, *steps: tuple) -> None:
        """Ask each step. An answer that says it lags may release nothing hidden, and is asked again after the pass."""
        for step in steps:
            value = service.ask(*step)
            for _pass in range(BEHIND_PASSES):
                if not behind(value):
                    break
                assert not releases(case, [(json.dumps(step), value)]), f"an answer that lags released a hidden name: {value!r:.900}"
                assert service.ask("settle"), "the background pass did not end"
                time.sleep(0.5)
                value = service.ask(*step)
            observed.append((f"{label}: {json.dumps(step, ensure_ascii=False)[:160]}", value))

    try:
        for step in (*STORED, *DERIVED, *OUTSIDE):
            service.ask(*step)
        with Process(writer, root, url) as other:
            for step in case.commits:
                done = other.ask(*step)
                assert refusal(done) is None, f"the second process could not commit {step!r:.200}: {done!r:.900}"
        if restart:
            service.__exit__(None)
            service = serve(root, url)
        observe("at once", *STORED, *OUTSIDE)
        observed.append(("the store's rows are derived", service.ask("settle")))
        observe("derived", *DERIVED, *case.reads, *OUTSIDE)
        # The first recall of a process builds its index after the reply, and a save's advice counts the pages in it.
        observed.append(("the recall index is built", service.ask("settle")))
        observe("save", *case.saves)
        observe("closing save", *SAVES)
        observed.append(("the store's rows are derived again", service.ask("settle")))
        observe("after the save", *STORED, *DERIVED, *case.reads, *OUTSIDE)
        observe("stored", ("rows", "SELECT path, body FROM store_pages ORDER BY path"),
                ("rows", "SELECT path, operation, COUNT(*) FROM store_audit GROUP BY path, operation ORDER BY path, operation"))
    except BaseException as error:
        service.__exit__(type(error))
        raise
    service.__exit__(None)
    return observed


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("writer", ["commit", "derive"])
def test_a_service_follows_a_commit_of_another_process(template, name, writer):
    follows(template, name, writer)


def test_a_service_starts_its_caches_again_after_a_commit_that_nobody_marked(template):
    """A service that only trusts the core's mark goes on releasing the page that this commit withheld."""
    follows(template, "registry", "unmarked")


def follows(template, name: str, writer: str) -> None:
    case = CASES[name]
    fresh = run(case, template, writer=writer, restart=True)
    landed = [refusal(value) for label, value in fresh if label.startswith(("save:", "closing save:"))]
    assert landed == [*(case.refusal for _save in case.saves), None, None], f"the fresh process saved otherwise: {landed}"
    assert not releases(case, fresh), "the fresh process released a hidden name, so the case proves nothing about it"
    for _attempt in range(2):
        warm = run(case, template, writer=writer, restart=False)
        shared = minted(fresh) & minted(warm)
        found = [(label, lines) for (label, mine), (_label, theirs) in zip(warm, fresh, strict=True)
                 if (lines := differences(canonical(label, mine, shared), canonical(label, theirs, shared)))]
        # The advice beside a save waits for no lock, so a busy moment can leave it out. A process that did not follow the
        # commit leaves it out each time.
        if not found or any(".vocabulary_advisory: serving None" not in line for _label, lines in found for line in lines):
            break
    differ = [line for label, lines in found for line in (f"  {label}", *lines)]
    problems = [*(f"withheld content reached the external audience: {label}" for label in releases(case, warm)), *differ]
    assert not problems, "\n".join([f"{name}: the serving process did not follow the commit", *problems])

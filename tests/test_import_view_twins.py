"""An import with files that its caller may not see reads as the same import without them, and no caller costs another a file.

Every case runs through the dispatcher, on the file backend and on the store. A twin stages the same bytes but for the
hidden files, so a reply, a count or a call that differs between the two is a sign that a hidden file exists.
"""

# ruff: noqa: F811 -- the fixtures of the neighbouring modules are imported and used by name
from __future__ import annotations

import difflib
import functools
import json
import os
import re
import shutil
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import pytest
import test_adoption_series as series
from _vault_backend import backend_writer, delete_page, page_bytes, write_page
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import vault_backend as vault_backend
from test_app_export_import import _private_journal_folder as _private_journal_folder
from test_app_export_import import claude_conversation, source_pages
from test_derived_identifier_egress import KB, _call, _materialize, _reset, _writer
from test_derived_identifier_egress import granted_writer as granted_writer
from test_takeout_sidecars import ALBUM, photo, sidecar, stage_takeout

from evermatter import (
    adoption_plan,
    adoption_run,
    export_expansion,
    import_filing,
    import_stage,
    import_windows,
    layout,
    lexstore,
    request_budget,
    write_intake,
)
from evermatter.collection_store import connection, preview, runtime
from evermatter.governance import connector_boundary
from evermatter.governance.principal import (
    RequestPrincipal,
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import mode, projector, relationship_files, relationships, write
from evermatter.vault_store import read as store_read

pytestmark = pytest.mark.timeout(900)
IMPORT_ID = "3f0e7c1a-6f0b-4f0e-9a57-0c7a51c0de01"
STAGE = f"_Imports/{IMPORT_ID}"
GUEST, OWNER = _writer("external"), None
WAYS = pytest.mark.parametrize("way", ("rule", "excluded"))
CHAT, OWN_CHAT = "chat/conversations.json", "own/conversations.json"
MEMBERS = {
    "box/open.md": b"# Open\n\nPlain words, see [[shut]] and [[plan]].\n",
    "box/plan.md": b"# Plan\n\nMore words.\n",
    "box/shut.md": b"# Shut\n\nMarmalade.\n",
    "box/other.json": b'{"marmalade": 1}\n',
    "box/skip.xyz": b"zzz",
    CHAT: json.dumps([claude_conversation(number) for number in range(2)]).encode(),
    OWN_CHAT: json.dumps([claude_conversation(number) for number in range(5, 7)]).encode(),
    **{f"{ALBUM}/IMG_{n}.jpg": photo(f"IMG_{n}.jpg") for n in (1, 2, 3)},
    **{f"{ALBUM}/IMG_{n}.jpg.json": sidecar(f"IMG_{n}.jpg", caption=f"Marmalade {n}" if n < 3 else "Quay") for n in (1, 2, 3)},
}
#: Each set of hidden files, with the glob of a rule that hides it. The rule is there before the stage, whose name no rule can know.
HIDDEN = {
    "some": (("box/shut.md", "box/other.json", CHAT, f"{ALBUM}/IMG_1.jpg.json", f"{ALBUM}/IMG_2.jpg.json", f"{ALBUM}/IMG_2.jpg"),
             ("box/shut.md", "box/other.json", "chat/**", f"{ALBUM}/IMG_1.jpg.json", f"{ALBUM}/IMG_2.*")),
    # Nothing that the pass of the sidecars or the reading of the exports could show is left for this caller.
    "every": ((CHAT, OWN_CHAT, "box/other.json", *(f"{ALBUM}/IMG_{n}.jpg.json" for n in (1, 2, 3))),
              ("chat/**", "own/**", "box/other.json", f"{ALBUM}/*.json")),
    "folder": ((CHAT,), ("chat", "chat/**")),
}


class _FixedIds:
    @staticmethod
    def uuid4() -> uuid.UUID:
        return uuid.UUID(IMPORT_ID)


class _SteadyBudget(request_budget.RequestBudget):
    """A budget that never runs down, so that a call stops for the work that it did and not for the speed of the machine."""

    def remaining(self) -> float:
        return self.seconds

#: The lists that every vault has. A folder without any page counts as not connected, and takes no save.
LISTS = {f"{KB}/index.md": "# Knowledge Base\n", f"{KB}/log.md": "# Log\n"}


@pytest.fixture(autouse=True)
def _steady_twins(monkeypatch: pytest.MonkeyPatch, granted_writer: None) -> None:
    """The same import ID for each stage, and a call that reads one staged file or one item of an export, as a long import does.

    A catalogue that a rebuild holds knows no earlier copy here, so the time of that rebuild adds no line to a reply.
    No case changes the layout of its vault, so it is read once: each look at it opens the store, and a call takes many.
    """
    monkeypatch.setattr(series, "uuid", _FixedIds)
    monkeypatch.setattr(layout, "managed_of", functools.cache(layout.managed_of))
    candidates = lexstore.payload_candidates
    monkeypatch.setattr(lexstore, "payload_candidates", lambda root, digest: candidates(root, digest) or ())
    monkeypatch.setattr(adoption_run, "_call_budget", lambda: _SteadyBudget(seconds=1e6))
    whole = export_expansion.expand
    monkeypatch.setattr(export_expansion, "expand", lambda root, import_id, **asked: whole(root, import_id, **{**asked, "keep_going": lambda: False}))


def _stage(tmp_path: Path, way: str, hidden: str, *, absent: bool = False) -> Path:
    """A vault with the stage, whose hidden files are closed to the guest by a rule or to everyone by the access file."""
    names, globs = HIDDEN[hidden]
    ruled = ",".join(f"_Imports/*/{glob}" for glob in globs) if way == "rule" else "Notes/Nowhere/**"
    vault = _materialize(tmp_path / ("without" if absent else "with") / "vault", LISTS, "external", ruled)
    assert stage_takeout(vault, {path: data for path, data in MEMBERS.items() if not absent or path not in names}) == IMPORT_ID
    if way == "excluded":
        excluded = "".join(f"  - {json.dumps(f'{STAGE}/{name}')}\n" for name in names)
        (vault / KB / "_access.yaml").write_text(f"excluded:\n{excluded}", encoding="utf-8")
    for path in (vault / STAGE).rglob("*"):
        if path.is_file():
            os.utime(path, (1700000000, 1700000000))
    _reset()
    return vault


def _studio(vault: Path, who: object, action: str, **arguments: object) -> dict:
    """One call. The pages that it committed to a store are then files before the next call, as the service's projector makes them."""
    reply = _call(vault, who, "adoption_studio", action=action, response_detail="full", **arguments)
    if mode.store_mode_for_reads(vault):
        with library_scope(), backend_writer(vault):
            assert not (unsettled := projector.drain(vault, preview.bound_writer(vault))), unsettled
    return reply


def _file(vault: Path, who: object, *, calls: int = 60, more: str | None = None) -> list[dict]:
    """The calls of `file` by this caller: at most `calls`, or until one says that the import is over."""
    replies: list[dict] = []
    for _number in range(calls):
        replies.append(_studio(vault, who, "file", **({"continuation": more} if more else {"path": STAGE})))
        assert "__error__" not in replies[-1], replies[-1]
        more = replies[-1].get("continuation")
        if not more:
            break
    return replies


def _to_the_end(vault: Path, who: object, *, more: str | None = None) -> list[dict]:
    replies = _file(vault, who, more=more)
    assert replies[-1]["filing"] == "done", replies[-1]
    return replies


def _timeless(value: object) -> object:
    """A reply without the parts that say how far the indexes of the pages are, which follow the time and not the import."""
    if isinstance(value, list):
        return [_timeless(part) for part in value]
    if not isinstance(value, dict):
        return value
    kept = {key: _timeless(part) for key, part in value.items() if key not in ("derived_components", "indexing", "first_question", "route")}
    if isinstance(kept.get("recall"), dict):
        kept["recall"] = {"sampled": kept["recall"].get("sampled")}
    return kept


#: What no two imports share: the identity in the name of a page, a run ID, and any other ID or digest. A name that starts with its date is none.
RANDOM = re.compile(
    r"(?<= \()[0-9a-f]{16}(?=\))|(?<=%20%28)[0-9a-f]{16}(?=%29)|[a-z]+-\d{8}-[0-9a-f]{8}\b"
    r"|(?<![\w\-])(?!\d{4}-\d\d-\d\d-)(?=[A-Za-z0-9\-]*\d)[A-Za-z0-9\-]{20,}\b"
)


def _plain(replies: list[dict]) -> list[str]:
    """The replies without the times and without `RANDOM`. The rest of the name of a page stays, so another name is a difference."""
    names: dict[str, str] = {}

    def name(match: re.Match) -> str:
        return names.setdefault(match.group(0), f"<id{len(names)}>")

    text = json.dumps(_timeless(replies), indent=1, sort_keys=True)
    text = re.sub(r"\d{4}-\d\d-\d\dT[\d:.+\-Z]+", "<time>", text)
    text = re.sub(r"\b[a-z]+-\d{4}-[0-9a-f]{8}\b", "<cursor>", text)
    text = re.sub(r'"([a-z_]*(?:seconds|elapsed|free_bytes))": [\d.]+', r'"\1": 0', text)
    text = re.sub(r'"plan_id": "[0-9a-f]+"', '"plan_id": 0', text)  # it seals random refs of the planned pages
    return RANDOM.sub(name, text).splitlines()


def _same(told: list[list[str]]) -> None:
    difference = [line for line in difflib.unified_diff(*told, "with", "without", n=1, lineterm="")]
    assert not difference, "\n".join(difference)[:4000]


NAME = "Sources/Imported/2026-12-25-notes-on-the-marmot-plan (0f0f0f0f0f0f0f0f).md"


@pytest.mark.parametrize("other, alike", (
    (NAME.replace("0f", "a1"), True),
    (NAME.replace("marmot", "beaver"), False),
    (NAME.replace(" (", "-2 ("), False),
    (NAME.replace(" (0f0f0f0f0f0f0f0f)", ""), False),
    (NAME.replace("0f0f0f0f0f0f0f0f", "0f0f0f0f"), False),
), ids=("another identity", "another title", "a second name", "no identity", "half an identity"))
def test_the_name_of_a_page_is_compared_but_for_its_random_part(other: str, alike: bool) -> None:
    """Catches a comparison of two imports that is silent on a page that a hidden file gave another name."""
    first, second = ([{"path": name, "source_ref": f"evermatter://source/{quote(name)}"}] for name in (NAME, other))
    assert (_plain(first) == _plain(second)) is alike


def _pages(vault: Path) -> dict[str, str]:
    """The text of each Source page of this import, by the path in the stage of the file that it was filed from."""
    return {
        page[0]["imported_from"].removeprefix(f"{STAGE}/"): page[1]
        for page in source_pages(vault).values() if page[0].get("imported_from")
    }


def _left(vault: Path) -> set[str]:
    stage = vault / STAGE
    return {path.relative_to(stage).as_posix() for path in stage.rglob("*") if path.is_file()} - {import_stage.SERIES_FILE}


def _reads(vault: Path, who: object, run_id: str) -> list[dict]:
    """Every other reply about the import: one run, the list of runs, the stage, its filing, and the evidence of a pack."""
    return [
        _studio(vault, who, "status", run_id=run_id), _studio(vault, who, "status"),
        _studio(vault, who, "status", path=STAGE), _studio(vault, who, "status", path=STAGE, view="filing"),
        _studio(vault, who, "work-item", run_id=run_id),
    ]


def _names_nothing_hidden(replies: list[dict], hidden: str) -> None:
    text = json.dumps(replies)
    named = [name for name in HIDDEN[hidden][0] if name in text or name.rsplit("/", 1)[-1] in text and "conversations" not in name]
    assert not named and "armalade" not in text and "chat/conversations items" not in text, named


@pytest.mark.parametrize("hidden", ("some", "every"))
@WAYS
def test_an_import_with_hidden_files_reads_as_the_import_without_them(way: str, hidden: str, tmp_path: Path) -> None:
    """Catches a transcript, a caption, a count, a wait or one more call that only a hidden file can cause."""
    calls, told, filed = [], [], []
    for absent in (False, True):
        vault = _stage(tmp_path, way, hidden, absent=absent)
        replies = _to_the_end(vault, GUEST)
        _names_nothing_hidden(replies, hidden)
        calls.append(len(replies))
        told.append(_plain([*replies, *_reads(vault, GUEST, replies[-1]["run_id"])]))
        filed.append(_pages(vault))
        names = [RANDOM.sub("", path) for path in source_pages(vault)]
        assert len(set(names)) == len(names), "two pages differ only in their random part, so it decides which comes first"
        if not absent:
            assert set(HIDDEN[hidden][0]) <= _left(vault), "a hidden file left the stage"

    assert calls[0] == calls[1], "a hidden file costs a call"
    _same(told)
    assert sorted(filed[0]) == sorted(filed[1])
    assert not any("armalade" in text for path, text in filed[0].items() if path != "box/shut.md")


@WAYS
def test_a_caller_who_may_not_see_an_export_is_not_told_that_it_stopped(way: str, tmp_path: Path) -> None:
    """Catches the stop, the state and the count of an export that another caller registered."""
    told = []
    for absent in (False, True):
        vault = _stage(tmp_path, way, "some", absent=absent)
        with library_scope():
            # The access file closes the export to the owner too, so the record is made while the file is open.
            closed = (vault / KB / "_access.yaml").read_bytes() if way == "excluded" else None
            if closed is not None:
                (vault / KB / "_access.yaml").unlink()
                _reset()
            export_expansion.find_exports(vault, IMPORT_ID)
            record = import_stage.read_expansion_state(vault, IMPORT_ID)
            assert (CHAT in record["exports"]) is not absent and OWN_CHAT in record["exports"]
            if not absent:
                record["stop"] = {"code": export_expansion.CODE_SPACE, "export": CHAT, "free_bytes": 5, "journal_space": False}
                import_stage.write_expansion_state(vault, IMPORT_ID, record)
            if closed is not None:
                (vault / KB / "_access.yaml").write_bytes(closed)
        _reset()
        replies = _to_the_end(vault, GUEST)
        _names_nothing_hidden(replies, "some")
        told.append(_plain(replies))
        if not absent:
            entry = import_stage.read_expansion_state(vault, IMPORT_ID)
            assert entry["exports"][CHAT]["state"] == export_expansion.WORKING and entry["stop"]["export"] == CHAT
    _same(told)


@pytest.mark.parametrize("order", ("guest first", "owner first", "in turns"))
def test_an_owner_gets_the_whole_import_whatever_a_restricted_caller_did_of_it(order: str, tmp_path: Path) -> None:
    """Catches a pass that a guest ended for everyone, a page that lost its hidden files, and a failure recorded for one."""
    vault = _stage(tmp_path, "rule", "some")
    guest_replies: list[dict] = []
    more = None
    if order == "owner first":
        more = _file(vault, OWNER, calls=3)[-1].get("continuation")
        guest_replies += _to_the_end(vault, GUEST, more=more)
    elif order == "guest first":
        guest_replies += _to_the_end(vault, GUEST)
    else:
        for number in range(12):
            reply = _file(vault, (OWNER, GUEST)[number % 2], calls=1, more=more)[-1]
            more = reply.get("continuation")
            if number % 2:
                guest_replies.append(reply)
    _names_nothing_hidden(guest_replies, "some")

    last = _to_the_end(vault, OWNER)[-1]

    pages = _pages(vault)
    whole = {path for path in MEMBERS if not path.endswith((".jpg.json", ".xyz"))}
    assert whole <= set(pages), whole - set(pages)
    assert sum(" items/" in path for path in pages) == 4, sorted(pages)
    assert not any(path.endswith(".jpg.json") for path in pages), "a sidecar was filed as a Source"
    captioned = {n for n in (1, 2, 3) if "## Description" in pages[f"{ALBUM}/IMG_{n}.jpg"]}
    assert captioned >= {2, 3}, "a caption that no guest could have cost is gone"
    assert last["progress"]["failed"] == 0, last["progress"]
    residual = json.dumps(last.get("finish") or last)
    # The one photo that the guest can file without its caption: the sidecar then never counts as one that gave it.
    assert ("IMPORT_SIDECAR_NOT_APPLIED" in residual) is (1 not in captioned), residual[:2000]
    assert (f"{ALBUM}/IMG_1.jpg.json" in _left(vault)) or 1 in captioned


def test_a_sidecar_that_a_restricted_caller_could_not_apply_stays_unfiled_for_good(tmp_path: Path) -> None:
    """Catches the discard of the only copy of a caption: its photo is filed, but by a caller who could not read the sidecar."""
    vault = _stage(tmp_path, "rule", "every")
    _to_the_end(vault, GUEST)
    assert not any("## Description" in text for text in _pages(vault).values())
    (vault / KB / "_Governance" / "rules" / "w.yaml").unlink(missing_ok=True)
    for _look in range(2):
        last = _to_the_end(vault, OWNER)[-1]
        with library_scope():
            residual = adoption_run.status(vault, run_id=last["run_id"])["finish"]["residual"]
        assert residual["by_reason"].get("IMPORT_SIDECAR_NOT_APPLIED", {}).get("files") == 3 == residual["unfiled"]["files"], residual
        assert "3 files need review" in residual["summary"], residual


def test_a_restricted_caller_applies_the_page_of_an_owner_without_the_files_that_are_hidden(tmp_path: Path) -> None:
    """Catches a failure for a hidden file, a hidden file or a hidden caption that the guest files, and one that no later call files."""
    vault = _stage(tmp_path, "rule", "some")
    with library_scope():
        while export_expansion.expand(vault, IMPORT_ID):
            pass  # the owner reads the sidecars, so the page plans the photo with a caption that the guest may not see
    started = _studio(vault, OWNER, "start", path=STAGE)
    run_id = started["run_id"]
    chosen = [f"{STAGE}/{name}" for name in ("box/open.md", "box/plan.md", "box/shut.md", f"{ALBUM}/IMG_1.jpg")]
    _studio(vault, OWNER, "select", run_id=run_id, include=chosen)
    planned = _studio(vault, OWNER, "plan", run_id=run_id)
    assert "__error__" not in planned, planned
    with library_scope():
        plan = adoption_run.AdoptionRunStore(vault).load(run_id)["plan"]
    assert sorted(item["original_path"] for item in plan["items"]) == sorted(chosen)
    assert "Marmalade 1" in json.dumps(plan)

    seen = _studio(vault, GUEST, "status", run_id=run_id)
    _names_nothing_hidden([seen], "some")
    applied = _studio(vault, GUEST, "apply", run_id=run_id, plan_id=plan["plan_id"])
    while applied.get("continuation"):
        applied = _studio(vault, GUEST, "apply", run_id=run_id, continuation=applied["continuation"])
    finished = _studio(vault, GUEST, "finish", run_id=run_id)
    _names_nothing_hidden([applied, finished], "some")
    assert set(_pages(vault)) == {"box/open.md", "box/plan.md"}

    _to_the_end(vault, OWNER)
    pages = _pages(vault)
    assert "Marmalade" in pages["box/shut.md"] and "Marmalade 1" in pages[f"{ALBUM}/IMG_1.jpg"]


def test_a_run_of_a_hidden_folder_reads_as_a_run_that_does_not_exist(tmp_path: Path) -> None:
    vault = _stage(tmp_path, "rule", "folder")
    run_id = _studio(vault, OWNER, "start", path=f"{STAGE}/chat")["run_id"]
    guessed = f"{run_id[:-1]}{'0' if run_id[-1] != '0' else '1'}"

    for action, arguments in {"status": {}, "select": {"include": [f"{STAGE}/chat"]}, "plan": {}, "cancel": {}, "work-item": {}}.items():
        hidden, absent = (_studio(vault, GUEST, action, run_id=asked, **arguments) for asked in (run_id, guessed))
        assert "__error__" in absent, (action, absent)
        assert json.dumps(hidden).replace(run_id, "<run>") == json.dumps(absent).replace(guessed, "<run>"), action
    assert run_id not in json.dumps(_studio(vault, GUEST, "status"))
    assert _studio(vault, OWNER, "status", run_id=run_id)["phase"] == "selecting"


@pytest.mark.parametrize("way", ["rule", "excluded"])
def test_a_guest_cannot_read_the_record_that_an_import_keeps_of_every_file(way: str, tmp_path: Path) -> None:
    """The record holds each caption, title, hash and size, so a guest who reads it as a data file sees past their view."""
    vault = _stage(tmp_path, way, "some")
    run_id = _studio(vault, OWNER, "start", path=STAGE)["run_id"]
    _studio(vault, OWNER, "select", run_id=run_id, include=[STAGE])
    _studio(vault, OWNER, "plan", run_id=run_id)
    records = {f"{KB}/_Adoption/runs/{run_id}/run.json": "inventory", f"{STAGE}/{import_stage.SERIES_FILE}": None,
               f"{KB}/_Adoption/stage-runs/{IMPORT_ID}.json": None}
    for path, rows in records.items():
        assert (vault / path).is_file(), path
        absent = f"{path[:-5]}-none.json"
        for command, asked in (
            ("query_dataset", {"path": path, **({"record_path": rows} if rows else {})}),
            ("read_memory", {"path": path}),
            ("transfer_artifact", {"operation": "download", "artifact": path}),
        ):
            key = "path" if "path" in asked else "artifact"
            shown, missing = (json.dumps(_call(vault, GUEST, command, **{**asked, key: name})) for name in (path, absent))
            assert shown.replace(path, "<record>") == missing.replace(absent, "<record>"), (command, path)
        folder, _, name = path.rpartition("/")
        assert name not in json.dumps(_call(vault, GUEST, "browse_memory", path=folder)), path
    assert run_id not in json.dumps(_call(vault, GUEST, "browse_memory", path=f"{KB}/_Adoption"))
    rows = _call(vault, OWNER, "query_dataset", path=f"{KB}/_Adoption/runs/{run_id}/run.json", record_path="inventory")
    assert rows.get("total_rows"), rows


@pytest.mark.parametrize("bound", (True, False), ids=("a client with limits", "no client"))
def test_a_guest_cannot_read_the_report_page_of_an_import_that_counts_every_file(
    bound: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guest = GUEST if bound else READER
    if not bound:
        monkeypatch.delenv(connector_boundary.CONFIG_ENV)
    vault = _stage(tmp_path, "rule", "some")
    _to_the_end(vault, OWNER)
    listed = json.dumps(_call(vault, OWNER, "browse_memory", path=f"{KB}/_Adoption"))
    reports = [f"{KB}/_Adoption/{name}" for name in sorted(set(re.findall(r"\d{4}-\d\d-\d\d-adoption-run-[\w-]+\.md", listed)))]
    assert reports, listed
    for report in reports:
        absent = f"{report[:-3]}-none.md"
        shown, missing = (json.dumps(_call(vault, guest, "read_memory", path=path)) for path in (report, absent))
        assert shown.replace(report[:-3], "<report>") == missing.replace(absent[:-3], "<report>")
        assert "Applied" in json.dumps(_call(vault, OWNER, "read_memory", path=report))
    judged: list[str] = []
    levels = adoption_run.egress.path_levels

    def recorded(root: Path, basis: object, paths: object, *rest: object, **options: object) -> dict[str, int]:
        judged.extend(paths)
        return levels(root, basis, paths, *rest, **options)

    monkeypatch.setattr(adoption_run.egress, "path_levels", recorded)
    told = json.dumps([_call(vault, guest, "browse_memory", path=f"{KB}/_Adoption"), _call(vault, guest, "browse_memory", path=KB),
                       _call(vault, guest, "ask_memory", query="adoption run applied")])
    assert "-adoption-run-" not in told
    assert not [path for path in judged if "-adoption-run-" in path]  # its name decides a report, so no view judges it


TAGGED = "01ARZ3NDEKTSV4RRFFQ69G5FC1"
READER = RequestPrincipal(audience_id="external", surface="mcp", resolved=True)


@pytest.mark.timeout(600)
@pytest.mark.parametrize("way", ("tag", "rule", "excluded"))
def test_a_file_stays_hidden_once_the_owner_has_filed_it(way: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A tag is in the text of a file, so only the page that it was filed as can say that a file which left the stage is hidden."""
    def page(title: str, tag: str) -> bytes:
        return f"---\ntype: note\ntitle: {title}\ntags: [{tag}]\n---\n\n# {title}\n\nWords of {title}.\n".encode()

    monkeypatch.delenv(connector_boundary.CONFIG_ENV)  # with it a caller without a client sees nothing at all
    told = []
    for absent in (False, True):
        ruled = "_Imports/*/box/marmot plan.md,Sources/**/*armot*" if way == "rule" else "Notes/Nowhere/**"
        vault = _materialize(tmp_path / ("without" if absent else "with") / "vault", LISTS, "external", ruled)
        members = {"box/open.md": page("Open", "garden"), "box/other.md": page("Other", "garden")}
        assert stage_takeout(vault, members if absent else {**members, "box/marmot plan.md": page("Marmot plan", "private")}) == IMPORT_ID
        for path in (vault / STAGE / "box").iterdir():
            os.utime(path, (1700000000, 1700000000))
        governance = vault / KB / "_Governance"
        if way == "tag":
            (governance / "scopes" / "tagged.yaml").write_text(
                f'governance_version: 1\nid: {TAGGED}\nname: Tagged\ntags: ["private"]\n', encoding="utf-8")
            (governance / "rules" / "tagged.yaml").write_text(
                f'governance_version: 1\nid: {TAGGED[:-1]}2\nscope_ids: ["{TAGGED}"]\naudience: external\nceiling: 0\n', encoding="utf-8")
        elif way == "excluded":
            (vault / KB / "_access.yaml").write_text(f'excluded:\n  - "{STAGE}/box/marmot plan.md"\n', encoding="utf-8")
        _reset()
        run_id = _to_the_end(vault, None)[-1]["run_id"]
        replies = [*_reads(vault, READER, run_id), _studio(vault, READER, "status", run_id=run_id, view="full")]
        assert "armot" not in json.dumps(replies) and "box/open.md" in json.dumps(replies)
        told.append(_plain(replies))
    _same(told)


def _two_filed_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    monkeypatch.delenv(connector_boundary.CONFIG_ENV)
    vault = _materialize(tmp_path / "vault", LISTS, "external", "Notes/Nowhere/**")
    members = {f"{folder}/{name}.md": f"# {name}\n\nWords of {name}.\n".encode() for folder, name in
               (("one", "alder"), ("one", "birch"), ("two", "cedar"), ("two", "douglas"))}
    assert stage_takeout(vault, members) == IMPORT_ID
    _reset()
    runs = []
    for folder in ("one", "two"):
        reply = _studio(vault, OWNER, "file", path=f"{STAGE}/{folder}")
        runs.append(reply["run_id"])
        while reply.get("continuation"):
            reply = _studio(vault, OWNER, "file", continuation=reply["continuation"])
    return vault, runs


def test_a_call_of_a_guest_judges_the_filed_pages_of_the_runs_that_it_shows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault, (first, _second) = _two_filed_runs(tmp_path, monkeypatch)
    judged: list[str] = []
    admitted = adoption_run.egress.admitted

    def counted(keep: object, paths: object, **options: object) -> frozenset[str]:
        judged.extend(paths := list(paths))
        return admitted(keep, paths, **options)

    monkeypatch.setattr(adoption_run.egress, "admitted", counted)
    status = _studio(vault, READER, "status", path=STAGE)
    assert len(status["runs"]) == 2 and (status["adopted_files"], status["complete"]) == (None, False)
    assert not judged
    _studio(vault, READER, "status", run_id=first, view="full")
    assert "not counted" not in _studio(vault, OWNER, "file", path=f"{STAGE}/one")["summary"]
    names = {name for name in ("alder", "birch", "cedar", "douglas") if any(name in path for path in judged)}
    assert names == {"alder", "birch"} and len(judged) == len(set(judged))
    for wanted, folder in (("one", "one"), ("two", "two")):
        judged.clear()
        reply = _studio(vault, READER, "file", path=f"{STAGE}/{folder}")
        assert "Earlier pages that other callers filed are not counted" in reply["summary"], reply
        assert len(judged) == len(set(judged)) <= 2, (wanted, judged)


@pytest.mark.parametrize("way", ("rule", "excluded", "none"))
def test_a_filed_file_whose_page_has_moved_stays_in_the_import_only_while_no_page_can_be_hidden(
    way: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, (first, _second) = _two_filed_runs(tmp_path, monkeypatch)
    if way != "rule":
        shutil.rmtree(vault / KB / "_Governance")
    _reset()
    (page,) = [path for path in source_pages(vault) if "alder" in path]
    moved = _call(vault, OWNER, "manage_memory_file", operation="move", old_path=page, new_path=f"{KB}/Sources/Shut/alder.md", reason="Tidied away.")
    assert "__error__" not in moved, moved
    if way == "excluded":
        (vault / KB / "_access.yaml").write_text("excluded:\n  - Sources/Shut\n", encoding="utf-8")
    _reset()
    told = json.dumps(_studio(vault, READER, "status", run_id=first, view="full"))
    assert "birch" in told and ("alder" in told) is (way == "none")


@pytest.mark.parametrize("ruled", (True, False), ids=("rules", "no rules"))
def test_a_filed_file_whose_page_was_removed_by_hand_stays_in_the_import_only_while_no_page_can_be_hidden(
    ruled: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, (first, _second) = _two_filed_runs(tmp_path, monkeypatch)
    if not ruled:
        shutil.rmtree(vault / KB / "_Governance")
    _reset()
    (page,) = [path for path in source_pages(vault) if "alder" in path]
    assert "alder" in json.dumps(_studio(vault, READER, "status", run_id=first, view="full"))
    (vault / page).unlink()
    _reset()
    told = json.dumps(_studio(vault, READER, "status", run_id=first, view="full"))
    # A store holds the page until it takes in the removal, and the guest may read it for as long.
    still_held = store_read.holds_file(vault, page)
    assert "birch" in told and ("alder" in told) is (still_held or not ruled)
    assert ("__error__" not in _call(vault, READER, "read_memory", path=page)) is still_held
    assert "alder" in json.dumps(_studio(vault, OWNER, "status", run_id=first, view="full"))


def test_a_guest_hears_of_no_import_whose_whole_stage_is_hidden(tmp_path: Path) -> None:
    vault = _materialize(tmp_path / "vault", LISTS, "external", "_Imports/**")
    assert stage_takeout(vault, dict(MEMBERS)) == IMPORT_ID
    _reset()
    with request_scope(GUEST):
        assert import_windows.census(vault) == []
    with library_scope():
        assert [window.import_id for window in import_windows.census(vault)] == [IMPORT_ID]


def test_a_run_reads_as_one_that_does_not_exist_while_the_rules_cannot_be_read(tmp_path: Path) -> None:
    vault = _stage(tmp_path, "rule", "folder")
    run_id = _studio(vault, OWNER, "start", path=f"{STAGE}/chat")["run_id"]
    guessed = f"{run_id[:-1]}{'0' if run_id[-1] != '0' else '1'}"
    (vault / KB / "_Governance/scopes/broken.yaml").write_text("governance_version: [\n", encoding="utf-8")
    _reset()
    with request_scope(GUEST):
        store = adoption_run.AdoptionRunStore(vault)
        hidden, absent = (_refusal(vault, store, asked) for asked in (run_id, guessed))
    assert hidden.replace(run_id, "<run>") == absent.replace(guessed, "<run>") and "RUN_NOT_FOUND" in absent


def _refusal(vault: Path, store: adoption_run.AdoptionRunStore, run_id: str) -> str:
    with pytest.raises(adoption_run.AdoptionRunError) as refused:
        adoption_run.load_in_view(vault, store, run_id)
    return str(refused.value)


def test_an_owner_of_a_vault_without_rules_reads_with_no_view(tmp_path: Path) -> None:
    """The view costs a walk and a look at each path. A caller who has none may not pay for it."""
    vault = _stage(tmp_path, "rule", "some")
    with library_scope():
        assert import_stage.caller_view(vault) is None and import_stage.hidden_members(vault, IMPORT_ID) is None
        assert import_stage.hidden_from_caller(vault) is None


def _before_projection(vault: Path, action: str, **arguments: object) -> dict:
    """One call of the owner's, as `_studio` makes it, but the pages that it commits to a store become no files."""
    reply = _call(vault, OWNER, "adoption_studio", action=action, response_detail="full", **arguments)
    assert "__error__" not in reply, reply
    return reply


def _run_of(vault: Path, run_id: str) -> dict:
    """The whole run; a reply over the dispatcher is a short form without its plan and its residual."""
    with library_scope():
        return adoption_run.status(vault, run_id=run_id)


def test_an_import_ends_with_nothing_left_out_before_its_pages_are_files(vault_backend: str, tmp_path: Path) -> None:
    """Catches a `finish` that looks for a filed page on the disk only: a store writes the page there later, so every text read as left out."""
    vault = _materialize(tmp_path / "vault", LISTS, "external", "Notes/Nowhere/**")
    members = {"box/alder.md": b"# Alder\n\nWords of alder.\n", "box/birch.json": b'{"birch": 1}\n', CHAT: MEMBERS[CHAT]}
    assert stage_takeout(vault, members) == IMPORT_ID
    _reset()

    reply = _before_projection(vault, "file", path=STAGE)
    while reply.get("continuation"):
        reply = _before_projection(vault, "file", continuation=reply["continuation"])

    assert reply["filing"] == "done", reply
    if vault_backend == "store":
        assert not source_pages(vault), "a page is a file already, so this import does not show the fault"
    assert not _left(vault), "the import ended with texts left out"
    # The reply names the import's last run. The app export brings a second scan, which also plans the texts that stayed
    # behind. When every file of that run fails, it is closed and has no `finish`: that is why the folder is asked first.
    last = _run_of(vault, reply["run_id"])
    assert last.get("finish"), f"the import's last run has no finish: {last['phase']}"
    assert last["finish"]["residual"]["by_reason"] == {}, last["finish"]["residual"]


def test_finish_keeps_a_staged_text_that_its_committed_page_does_not_hold(vault_backend: str, tmp_path: Path) -> None:
    """Catches a staged copy that is removed for what a file says, while the page that the vault serves holds other text or is gone."""
    vault = _materialize(tmp_path / "vault", LISTS, "external", "Notes/Nowhere/**")
    members = {f"box/{name}.md": f"# {name}\n\nWords of {name}.\n".encode() for name in ("alder", "birch", "cedar")}
    assert stage_takeout(vault, members) == IMPORT_ID
    _reset()
    run_id = _studio(vault, OWNER, "start", path=STAGE)["run_id"]
    _studio(vault, OWNER, "select", run_id=run_id, include=[STAGE])
    planned = _studio(vault, OWNER, "plan", run_id=run_id)
    assert "__error__" not in planned, planned
    applied = _studio(vault, OWNER, "apply", run_id=run_id, plan_id=_run_of(vault, run_id)["plan"]["plan_id"])
    while applied.get("continuation"):
        applied = _studio(vault, OWNER, "apply", run_id=run_id, continuation=applied["continuation"])
    assert _run_of(vault, run_id)["phase"] == "applied", applied
    pages = {name: next(path for path in source_pages(vault) if name in path) for name in ("alder", "birch", "cedar")}
    edited = page_bytes(vault, pages["alder"]).replace(b"Words of alder", b"Other words")
    if vault_backend == "store":
        write_page(vault, pages["alder"], edited)
        assert b"Words of alder" in (vault / pages["alder"]).read_bytes(), "the file already follows the store"
    else:
        (vault / pages["alder"]).write_bytes(edited)
    delete_page(vault, pages["birch"])
    _reset()

    reply = _before_projection(vault, "finish", run_id=run_id)
    while reply.get("continuation"):
        reply = _before_projection(vault, "finish", run_id=run_id, continuation=reply["continuation"])

    kept = {name: members[name] for name in ("box/alder.md", "box/birch.md")}
    ended = _run_of(vault, run_id)
    assert ended["phase"] == "done" and _left(vault) == set(kept), reply
    assert {name: (vault / STAGE / name).read_bytes() for name in kept} == kept
    assert ended["finish"]["residual"]["by_reason"] == {"source_differs": {"files": 2, "bytes": sum(map(len, kept.values()))}}


STORE = pytest.mark.parametrize("vault_backend", ("store",), indirect=True)
TREES = ("alder", "birch", "cedar")


def _staged_trees(tmp_path: Path, ruled: str = "Notes/Nowhere/**", extra: dict[str, bytes] | None = None) -> tuple[Path, dict[str, bytes]]:
    vault = _materialize(tmp_path / "vault", LISTS, "external", ruled)
    members = {f"box/{name}.md": f"# {name}\n\nWords of {name}.\n".encode() for name in TREES}
    assert stage_takeout(vault, {**members, **(extra or {})}) == IMPORT_ID
    _reset()
    return vault, members


def _applied(vault: Path) -> str:
    """The run of the staged folder, applied by the owner in the calls of the step path, with no page a file yet in store mode."""
    run_id = _before_projection(vault, "start", path=STAGE)["run_id"]
    _before_projection(vault, "select", run_id=run_id, include=[STAGE])
    _before_projection(vault, "plan", run_id=run_id)
    plan_id = _run_of(vault, run_id)["plan"]["plan_id"]
    reply = _before_projection(vault, "apply", run_id=run_id, plan_id=plan_id)
    while reply.get("continuation"):
        reply = _before_projection(vault, "apply", run_id=run_id, plan_id=plan_id, continuation=reply["continuation"])
    assert _run_of(vault, run_id)["phase"] == "applied", reply
    return run_id


def _finished(vault: Path, run_id: str) -> dict:
    """The whole run, once the calls of `finish` have closed it."""
    reply = _before_projection(vault, "finish", run_id=run_id)
    while reply.get("continuation"):
        reply = _before_projection(vault, "finish", run_id=run_id, continuation=reply["continuation"])
    ended = _run_of(vault, run_id)
    assert ended["phase"] == "done", reply
    return ended


def _targets(vault: Path, run_id: str) -> dict[str, str]:
    """The page of each tree, by the tree's name, as the run recorded it."""
    outcomes = adoption_run.AdoptionRunStore(vault).load(run_id)["outcomes"]
    return {name: outcomes[f"{STAGE}/box/{name}.md"]["target_path"] for name in TREES}


def _edit_run(vault: Path, run_id: str, change: Callable[[dict], None]) -> None:
    with library_scope(), backend_writer(vault):
        store = adoption_run.AdoptionRunStore(vault)
        run = store.load_for_update(run_id)
        change(run)
        store.save(run)


def _forget_compared(run: dict) -> None:
    for outcome in run["outcomes"].values():
        outcome.pop("compared", None)


def _ended_before_the_repair(vault: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """An import that ended while `finish` found no page for any text: each is saved, and each is recorded as `source_differs`."""
    run_id = _applied(vault)
    with monkeypatch.context() as earlier:
        earlier.setattr(adoption_run, "_text_source_holds", lambda *_: False)
        _finished(vault, run_id)
    _edit_run(vault, run_id, _forget_compared)
    return run_id


def _outcomes(vault: Path, run_id: str) -> dict[str, tuple]:
    outcomes = adoption_run.AdoptionRunStore(vault).load(run_id)["outcomes"]
    return {name: tuple(outcomes[f"{STAGE}/box/{name}.md"].get(key) for key in ("consumed", "stays")) for name in TREES}


FILED, DIFFERS = (True, None), (None, "source_differs")


@contextmanager
def _server(vault: Path) -> Iterator[import_filing.Filer]:
    """The filer of a server that starts: its scan has run, and the test makes its calls."""
    _reset()
    with runtime.one_reads_pool(vault), backend_writer(vault):
        filer = import_filing.Filer(vault)
        filer.scan()
        yield filer


def _run_filer(filer: import_filing.Filer) -> dict:
    for _call_number in range(40):
        if filer.run_once(IMPORT_ID) is None:
            return import_filing.read_record(filer.vault_root, IMPORT_ID)
    raise AssertionError("the filer still had a call to make")


def _files_of(folder: Path) -> dict[str, bytes]:
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def test_a_finished_import_that_left_out_saved_texts_is_put_right_at_the_next_start(
    vault_backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches an import that ended with saved texts recorded as `source_differs` and that says so for ever, with their copies in the stage."""
    vault, members = _staged_trees(tmp_path)
    owner = write_intake.principal_record(owner_principal(surface="library"))
    with monkeypatch.context() as earlier, _server(vault) as filer:
        earlier.setattr(adoption_run, "_text_source_holds", lambda *_: False)
        filer.register(IMPORT_ID, principal=owner, surface=None)
        before = _run_filer(filer)
        import_filing._update(vault, IMPORT_ID, lambda record: record.pop("compared", None) and None)
    assert before["state"] == "done" and before["left_out"]["by_reason"] == {"source_differs": 3}, before
    [run] = adoption_run.AdoptionRunStore(vault).runs_at(STAGE)
    _edit_run(vault, run["run_id"], _forget_compared)
    pages = _targets(vault, run["run_id"])
    edited = page_bytes(vault, pages["cedar"]).replace(b"Words of cedar", b"Other words")
    if vault_backend == "store":
        assert not source_pages(vault), "a page is a file already, so this import does not show the fault"
        write_page(vault, pages["cedar"], edited)
        # The person moved this page since the import ended. Only the store says where it is.
        _move_page(vault, pages["birch"], pages["birch"].replace("birch", "silver"))
    else:
        (vault / pages["cedar"]).write_bytes(edited)

    with library_scope():
        assert import_filing.read_view(vault, IMPORT_ID)["state"] == "done"
        assert not adoption_run.filing_done(vault, STAGE, adoption_run.AdoptionRunStore(vault).runs_at(STAGE))
    assert _outcomes(vault, run["run_id"]) == dict.fromkeys(TREES, DIFFERS), "a read compared the copies"
    with _server(vault) as filer:
        assert IMPORT_ID in filer._due
        after = _run_filer(filer)

    assert _outcomes(vault, run["run_id"]) == {"alder": FILED, "birch": FILED, "cedar": DIFFERS}
    assert {name: (vault / STAGE / name).read_bytes() for name in _left(vault)} == {"box/cedar.md": members["box/cedar.md"]}
    assert after["state"] == "done" and after["needs"] == [] and after["stop"] is None
    assert after["left_out"] == {
        "count": 1, "files": 1, "by_reason": {"source_differs": 1}, "items": [{"path": "box/cedar.md", "code": "source_differs"}], "truncated": False}
    finish = _run_of(vault, run["run_id"])["finish"]
    assert finish["residual"]["by_reason"] == {"source_differs": {"files": 1, "bytes": len(members["box/cedar.md"])}} and finish["consumed"] == 2

    state = _files_of(adoption_run.AdoptionRunStore(vault).run_dir(run["run_id"]))
    with _server(vault) as filer:
        assert IMPORT_ID not in filer._due and filer.run_once(IMPORT_ID) is None
    assert _before_projection(vault, "file", path=STAGE)["filing"] == "done"
    assert _files_of(adoption_run.AdoptionRunStore(vault).run_dir(run["run_id"])) == state
    assert import_filing.read_record(vault, IMPORT_ID) == after


def _move_page(vault: Path, old: str, new: str) -> None:
    with backend_writer(vault):
        write.commit(preview.bound_writer(vault), write.StoreChange(
            write.Origin.GOVERNED, "a person moves a page", moves=(write.PageMove(old, new),)))


def test_a_comparison_that_stops_between_a_removal_and_its_record_is_settled_by_the_next_call(
    vault_backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a copy that is gone while its text still reads as left out, because the call that removed it kept no record."""
    vault, _members = _staged_trees(tmp_path)
    run_id = _ended_before_the_repair(vault, monkeypatch)
    with monkeypatch.context() as stopped:
        stopped.setattr(adoption_run.AdoptionRunStore, "save_changes", _stops)
        assert "__error__" in _call(vault, OWNER, "adoption_studio", action="file", path=STAGE), "the call compared nothing"
    assert not _left(vault) and _outcomes(vault, run_id) == dict.fromkeys(TREES, DIFFERS)

    reply = _before_projection(vault, "file", path=STAGE)

    assert reply["filing"] == "done" and _outcomes(vault, run_id) == dict.fromkeys(TREES, FILED)
    assert adoption_run.unfiled_members(vault, IMPORT_ID) == []


class _Stopped(Exception):
    """No other code raises or catches it."""


def _stops(*_arguments: object, **_named: object) -> None:
    raise _Stopped


def test_a_restricted_caller_compares_only_the_copies_that_it_sees(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a call that removes, counts or settles a staged file which its caller may not see."""
    vault, _members = _staged_trees(tmp_path, "_Imports/*/box/birch.md")
    run_id = _ended_before_the_repair(vault, monkeypatch)

    replies = _to_the_end(vault, GUEST)

    assert _outcomes(vault, run_id) == {"alder": FILED, "birch": DIFFERS, "cedar": FILED} and _left(vault) == {"box/birch.md"}
    assert "box/birch.md" not in json.dumps(replies)
    # The owner finished this page and has compared nothing since.
    finish = _run_of(vault, run_id)["finish"]
    assert finish["consumed"] == 2 and finish["residual"]["by_reason"]["source_differs"]["files"] == 1, finish
    _to_the_end(vault, OWNER)
    assert _outcomes(vault, run_id) == dict.fromkeys(TREES, FILED) and not _left(vault)


def test_an_owner_reads_the_counts_of_a_page_whose_copies_a_restricted_caller_settled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a page that offers a review and a discard to its owner for ever, because the call of another caller settled its copies."""
    vault, _members = _staged_trees(tmp_path)
    run_id = _ended_before_the_repair(vault, monkeypatch)
    assert {"review-residual", "discard"} <= {action["action"] for action in _run_of(vault, run_id)["next_actions"]}

    _to_the_end(vault, GUEST)

    assert _outcomes(vault, run_id) == dict.fromkeys(TREES, FILED) and not _left(vault)
    seen = _run_of(vault, run_id)
    assert seen["finish"]["consumed"] == 3 and seen["finish"]["residual"]["by_reason"] == {}, seen["finish"]
    assert not {"review-residual", "discard"} & {action["action"] for action in seen["next_actions"]}


def test_a_finish_that_stopped_after_its_removals_finds_the_pages_that_are_no_files_yet(
    vault_backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches an index of imports that lists the files of Sources only: the copies are gone, and no page seems to hold their texts."""
    vault, _members = _staged_trees(tmp_path)
    run_id = _applied(vault)
    with monkeypatch.context() as stopped:
        stopped.setattr(adoption_run.AdoptionRunStore, "save", _stops)
        assert "__error__" in _call(vault, OWNER, "adoption_studio", action="finish", run_id=run_id)
    assert not _left(vault)

    assert _finished(vault, run_id)["finish"]["consumed"] == 3
    assert _outcomes(vault, run_id) == dict.fromkeys(TREES, FILED)
    assert adoption_run.unfiled_members(vault, IMPORT_ID) == []


@STORE
def test_the_index_of_a_store_reads_no_page_and_equals_the_index_of_its_files(
    vault_backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault, _members = _staged_trees(tmp_path)
    run_id = _applied(vault)
    adoption_plan._SOURCE_PAGES.clear()
    with monkeypatch.context() as watched, library_scope():
        for reader in ("page", "bodies", "iter_bodies", "body_prefixes"):
            watched.setattr(store_read.StoreSnapshot, reader, _stops)
        stored = adoption_plan.read_import_index(vault)
        paths = adoption_plan.source_page_paths(vault)
    assert {entry.path for entry in stored} == set(_targets(vault, run_id).values()) and not source_pages(vault)

    _studio(vault, OWNER, "status", run_id=run_id)  # its pages become files
    assert [rel for rel, _none in adoption_plan._source_files(vault) if not rel.endswith("Sources/index.md")] == paths
    assert [entry for rel in paths for entry in adoption_plan.page_import_entries(vault, vault / rel)] == stored


@STORE
def test_a_page_deleted_in_the_store_keeps_its_staged_copy_while_its_file_is_still_there(vault_backend: str, tmp_path: Path) -> None:
    """Catches a `finish` that believes the file which a deleted page leaves until the projector removes it."""
    vault, members = _staged_trees(tmp_path)
    run_id = _applied(vault)
    _studio(vault, OWNER, "status", run_id=run_id)  # its pages become files
    page = _targets(vault, run_id)["birch"]
    with backend_writer(vault):
        write.commit(preview.bound_writer(vault), write.StoreChange(
            write.Origin.GOVERNED, "a person deletes a page", deletes=(write.PageDelete(page),)))
    assert b"Words of birch" in (vault / page).read_bytes(), "the file already follows the store"

    _finished(vault, run_id)

    assert _outcomes(vault, run_id) == {"alder": FILED, "birch": DIFFERS, "cedar": FILED}
    assert (vault / STAGE / "box/birch.md").read_bytes() == members["box/birch.md"]


@STORE
def test_a_store_that_cannot_be_read_fails_the_finish_and_removes_nothing(
    vault_backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a fault of the store that reads as a page which does not hold its text."""
    vault, members = _staged_trees(tmp_path)
    run_id = _applied(vault)

    def unreadable(*_arguments: object) -> bytes:
        raise connection.CollectionStoreError("COLLECTION_STORE_UNREADABLE", "the store cannot be read")

    with monkeypatch.context() as broken:
        broken.setattr(store_read, "owned_bytes", unreadable)
        assert "__error__" in _call(vault, OWNER, "adoption_studio", action="finish", run_id=run_id)
    assert _left(vault) == set(members) and _outcomes(vault, run_id) == dict.fromkeys(TREES, (None, None))

    _finished(vault, run_id)
    assert _outcomes(vault, run_id) == dict.fromkeys(TREES, FILED) and not _left(vault)


@STORE
def test_a_page_whose_file_has_a_relations_block_still_holds_its_text(vault_backend: str, tmp_path: Path) -> None:
    """Catches a comparison with the block that the projector adds to the file of a page with a stored relation."""
    vault, _members = _staged_trees(tmp_path)
    run_id = _applied(vault)
    pages = _targets(vault, run_id)
    with store_read.snapshot(vault) as view:
        refs = {name: relationships.page_reference(view.page_meta(path).frontmatter_json) for name, path in pages.items()}
    with backend_writer(vault):
        write.commit(preview.bound_writer(vault), write.StoreChange(
            write.Origin.GOVERNED, "a person relates two pages", relationship_change=relationships.Change(
                actor="owner",
                identities=tuple(relationships.UnitIdentity(f"{name}-id", pages[name], name, refs[name]) for name in ("alder", "birch")),
                added=(relationships.Relationship("alder-link", "alder-id", "supports", "birch-id"),))))
    _studio(vault, OWNER, "status", run_id=run_id)  # its pages become files
    published = (vault / pages["alder"]).read_bytes()
    assert relationship_files.strip_block(published) != published, "the file has no block, so this page does not show the fault"

    _finished(vault, run_id)

    assert _outcomes(vault, run_id) == dict.fromkeys(TREES, FILED)


def test_the_count_of_read_media_does_not_need_the_pages_as_files(vault_backend: str, tmp_path: Path) -> None:
    """Catches a `finish` that calls imported media unknown because the page of a photo is no file yet."""
    vault, _members = _staged_trees(tmp_path, extra={"box/quay.jpg": photo("quay.jpg")})
    coverage = _finished(vault, _applied(vault))["finish"]["coverage"]

    assert sum(coverage["extraction"].values()) == 1 and "unknown" not in coverage["extraction"], coverage

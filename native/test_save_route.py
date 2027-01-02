"""Saves by the save core in a real managed service: the shipped manager, ingress, worker and engine.

Run it as the read door's test: ``PYTHONPATH=tests:src:benchmarks pytest -p conftest native/test_save_route.py``.
"""

from __future__ import annotations

import fcntl
import itertools
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import pytest
from read_door_service import Service, result_of
from test_read_door_service import created, page_of, store_mode_service
from test_read_engine import built_engine  # noqa: F401

from evermatter import access, kbdir, record_formats, reporting_detail, save_route, save_settings
from evermatter.governance import policy
from evermatter.mutation_lock import VaultMutationCoordinator
from evermatter.mutation_terminal import CAPTURE_SWEEP_NEXT

pytestmark = pytest.mark.timeout(900)

#: The commands that are on. A busy service answers a save as queued after two seconds and makes it later; here each
#: caller waits for its save, so that a test counts the saves that it has sent.
ON = {**{f"{save_route.SETTING_PREFIX}{command.upper()}": "on" for command in save_route.commands()},
      "EVERMATTER_SAVE_AUDIT": "on", "EVERMATTER_BUSY_INTAKE_AFTER_SECONDS": "600"}
#: The manifest of a collection whose rows are files.
SHELF = """---
type: collection
exomem_id: 00000000-0000-4000-8000-000000000209
title: Invented berths
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage: {strategy: markdown-items, source: Items, format_version: 1}
item_schema:
  natural_key: [buoy]
  fields:
    buoy: {type: string, required: true}
---
"""
#: A worker of this service fails its core at the next save that finds the file ``fault``, which names the point:
#: ``gone`` once the save is sent and before the core reads it, ``slow`` at the same point but only stopped, and
#: ``lost`` between the core's commit and its reply. The worker kills itself ``before`` it sends a save, or ``after``
#: the core made one. Four points are no failures, but changes while the core holds the store for the save: with
#: ``policy`` the owner adds a scope to the policy, with ``access`` a rule about a folder, with ``registry`` a file to
#: the registries, and with ``involvement`` the owner turns Evermatter down on this machine. With ``title`` another
#: program brings a collection that is kept in files and has the title of one in the store. It comes once the state of the
#: save is read and before the service looks at the files again. One that comes after that look can stay unseen.
#: With ``stuck`` the core stops there and does not run on. While the file ``unkillable`` is there, no process of the
#: service can kill its core.
#: A core that asks for the place of a page has not begun the save, so ``lost``, ``after`` and the changes wait for the
#: question that brings it. A busy machine makes the core take a save back as too long in the store. Python then makes
#: it, which is no fault that these tests are about, so the worker asks for it again. The file ``pauses`` holds how many
#: pauses without saves have passed for the worker, each just long enough for the reminder after one.
FAULTS = """
import os, signal, threading
from pathlib import Path
from evermatter import activation_manifest, capture_sweep, kbdir, prominence, read_engine_client, save_protocol, save_route
from evermatter import save_check, semantic_contract, service_manager, write_intake_kept
from evermatter.governance import catalog_publication, policy

save_route._OPEN = tuple(save_route.commands())  # the commands that a release still keeps in the service too
save_route.not_ready = dict  # and the operations that the daily audit has no rule for
save_check.BEHIND_SAVES = 1 << 30  # a test sends more saves in a moment than a person, and few tests are about the checks
service_manager.Supervisor.__init__.__kwdefaults__.update(restart_limit=1000)  # the worker of a module ends at each crash test
save_route._ACCEPTED.pop("manage_memory_file", None)  # and the kinds of change to a file that it still leaves to Python
write_intake_kept.WRITE_BOUND_SECONDS = 5.0  # as `tests/conftest.py` has it: no test here is about that time
sent = save_protocol.SaveClient.save

def ask(self, *arguments, **options):
    for _ in range(5):
        reply = sent(self, *arguments, **options)
        if reply.reason != "deadline":
            break
    return reply

unkillable = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("unkillable")

def spared(kill, answer):
    return lambda *arguments: answer if unkillable.exists() else kill(*arguments)

os.killpg = spared(os.killpg, None)
read_engine_client.ReadEngineClient._kill_engine = spared(read_engine_client.ReadEngineClient._kill_engine, False)

def stop(engine):
    os.kill(engine, signal.SIGSTOP)
    while Path(f"/proc/{engine}/stat").read_text().rpartition(")")[2].split()[0] != "T":
        pass

def change(point, engine):
    if point == "stuck":
        stop(engine)
        return
    if point == "involvement":
        prominence.write_prominence("off")
        return
    vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
    page, text = {
        "policy": (policy.governance_root(vault) / "scopes/boathouse.yaml", '''SCOPE'''),
        "access": (vault / kbdir.managed_join("_access.yaml"), "excluded: ['Old boathouse']\\n"),
        "registry": (vault / kbdir.managed_join("_Schema/boathouse.yaml"), "title: An invented registry\\n"),
        "title": (vault / kbdir.managed_join("Records/Odd shelf/_collection.md"), '''SHELF'''),
    }[point]
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(text)

stated = save_route._state

def stating(*arguments, **options):
    state = stated(*arguments, **options)
    fault = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("fault")
    if fault.exists() and fault.read_text() == "title":
        fault.unlink()
        change("title", None)
    return state

def asking(self, *arguments, **options):
    fault = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("fault")
    try:
        point = fault.read_text()
        fault.unlink()
    except OSError:
        return ask(self, *arguments, **options)
    if point == "bad_frame":
        command, args = arguments
        return ask(self, command, {**args, "unexpected": None}, **options)
    engine = self._engine[0]
    if point == "before":
        os.kill(os.getpid(), signal.SIGKILL)
    is_change, changed = point in ("policy", "access", "registry", "involvement", "stuck"), []
    if is_change:
        confirm = options["confirm"]
        def changing(fencing_token):
            change(point, engine)
            changed.append(point)
            return confirm(fencing_token)
        options = {**options, "confirm": changing}
    if is_change or point in ("lost", "after"):
        reply = ask(self, *arguments, **options)
        if reply.reason == save_protocol.UNPLACED or is_change and not changed or (
                point == "after" and reply.status != save_protocol.SAVED):
            fault.write_text(point)
        if is_change or fault.exists():
            return reply
        assert reply.status == save_protocol.SAVED, reply
        os.kill(os.getpid() if point == "after" else engine, signal.SIGKILL)
        return save_protocol.SaveReply(save_protocol.UNSETTLED, "engine_exit")
    stop(engine)
    if point == "gone":
        threading.Timer(0.3, os.kill, (engine, signal.SIGKILL)).start()
    return ask(self, *arguments, **options)

def refusing(gate, asked, refuse):
    # What Python's save asks, refused as Python refuses it while the file names the gate.
    def asking(vault, *arguments, **options):
        try:
            is_shut = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("refuses").read_text() == gate
        except OSError:
            is_shut = False
        # A reader's thread may build the corpus, so only the thread that saves is refused one.
        if is_shut and (gate != "corpus" or semantic_contract.refuses_build(vault)):
            raise refuse(vault)
        return asked(vault, *arguments, **options)
    return asking

activation_manifest.load_manifest = refusing(
    "manifest", activation_manifest.load_manifest,
    lambda _: activation_manifest.ActivationManifestError("ACTIVATION_MANIFEST_INVALID", "an invented fault"))
catalog_publication._prepare_markdown_batch = refusing(
    "catalog", catalog_publication._prepare_markdown_batch,
    lambda _: catalog_publication.CatalogPublicationError("an invented fault"))
semantic_contract._build_corpus_context_with_census = refusing(
    "corpus", semantic_contract._build_corpus_context_with_census, semantic_contract._store_corpus_warming)

def later():
    pauses = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("pauses")
    return clock() + capture_sweep.QUIET_SECONDS * (int(pauses.read_text()) if pauses.exists() else 0)

clock, capture_sweep._clock = capture_sweep._clock, later
save_protocol.SaveClient.save = asking
save_route._state = stating
""".replace("SCOPE", """governance_version: 1
id: 01ARZ3NDEKTSV4RRFFQ69G5FC0
name: The invented boathouse
paths: ["Boathouse/**"]
""").replace("SHELF", SHELF)


def open_every_command(service: Service) -> None:
    """Let the next worker send each ported command to the core, and take the faults."""
    packages = next((service.root / "release").glob("lib/python*/site-packages"))
    (packages / "save_faults.py").write_text(FAULTS)
    (packages / "z_save_faults.pth").write_text(  # after the one that finds the package
        "import os, sys; 'EVERMATTER_LOG_DIR' in os.environ and __import__('save_faults')\n")


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine) -> Iterator[Service]:  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("save"), built_engine) as found:
        open_every_command(found)
        found.running(**ON)
        found.owner, found.intake = found.token(), found.run(INTAKE)
        found.pages = [created(found, f"{name} care", f"The invented {name.lower()} is green.")["path"]
                       for name in ("Pump", "Winch", "Tiller")]
        yield found


def _confirmed(send: Callable[[], dict]) -> dict:
    """The answer to a call with a key, sent again while the service could not confirm the caller's access after the call
    ran, as on a machine that is too busy for that check. The save may be made by then, so this needs the key."""
    for _ in range(5):
        reply = send()
        if isinstance(reply.get("result"), dict):
            reply = reply["result"]  # MCP wraps the answer of a tool that declares no fields of its own
        if (reply.get("error") or {}).get("code") != "AUTHORIZATION_CHANGED_BEFORE_RESULT":
            break
        time.sleep(0.5)
    return reply


def _observe(service: Service, page: str, text: str, key: str | None = None) -> dict:
    """The answer to one observation, sent again under its key while the service says that it is busy."""
    for _ in range(20):
        def sent() -> dict:
            return service.mcp("add_observation", {
                "note": page, "category": "finding", "text": text, "unlinked_reason": "An invented remark stands alone.",
            }, service.owner, key=key)

        reply = sent() if key is None else _confirmed(sent)
        if key is None or "error" not in reply or not reply["error"].get("retryable"):
            break
        time.sleep(0.5)
    assert "error" not in reply, (reply, service.tail())
    return reply


def _made(service: Service, command: str = "add_observation") -> Counter[str]:
    """The saves by the core, and by Python under each reason, that the worker counts."""
    made: Counter[str] = Counter()
    for entry in service.get("/metrics.json").json()["counters"]:
        if entry["name"] == save_route.SAVES_METRIC and (said := entry["labels"])["command"] == command:
            made[said.get("reason", "core")] += entry["value"]
    return made


@contextmanager
def _telling_writers(service: Service, command: str = "add_observation") -> Iterator[None]:
    """A failed wait for a save of the core also tells who saves the command here, and why."""
    try:
        yield
    except AssertionError as error:
        error.add_note(_by_writer(service, command))
        raise


def _by_writer(service: Service, command: str = "add_observation") -> str:
    """The saves of the command by writer and reason. A service that never offers one to the core counts none of them, as
    on an SQLite that may not share a store, so its setting stands beside the counts."""
    setting = service.run(f"import json, os\nos.environ.update({service.settings!r})\nfrom evermatter import save_route\n"
                          f"print(json.dumps(save_route._setting({command!r})))")
    return f"The core for {command}: {setting}. The saves of this worker by writer: {dict(_made(service, command))}"


INTAKE = """
import json, os
from pathlib import Path
from evermatter import write_intake
print(json.dumps(str(write_intake.store_path(Path(os.environ["EVERMATTER_VAULT_PATH"])))))
"""


def _queue(service: Service) -> list[tuple[str, int]]:
    """The state of each save that the service has queued, in their order, and how many turns it had."""
    if not Path(service.intake).exists():  # the first save that waits makes it
        return []
    with closing(sqlite3.connect(f"file:{service.intake}?mode=ro", uri=True)) as store:
        return store.execute("SELECT state, attempts FROM intake ORDER BY seq").fetchall()


def _logged(service: Service, page: str) -> int:
    """How many saves of the page the service's log of the saves holds."""
    lines = (service.root / "logs" / "writes.jsonl").read_text(encoding="utf-8").splitlines()
    return sum(line["written_path"] == page for line in map(json.loads, lines))


def _queued_for(service: Service) -> list[str]:
    """Why each save was queued that got a receipt in place of an answer, in the order of the service's journal."""
    journal = (service.root / "logs" / "mutations.jsonl").read_text(encoding="utf-8").splitlines()
    return [row.get("error_code") for row in map(json.loads, journal) if row.get("outcome") == "queued"]


def _until_none_waits(service: Service, seconds: float = 60) -> None:
    service.until(lambda: not {"queued", "applying"} & {state for state, _ in _queue(service)}, seconds)


def _on_core(service: Service, page: str, **settings: str) -> None:
    """Save until the core makes a save: the first after a start of the worker or of the engine may be Python's. Leaves
    no save in the queue, because every later one would then have to wait behind it."""
    def core_saved() -> bool:
        before = _made(service)["core"]
        if _observe(service, page, f"The invented core was asked at {time.monotonic():.0f}.").get("state") == "queued":
            _until_none_waits(service)
        return _made(service)["core"] > before

    service.running(**{**ON, **settings})
    with _telling_writers(service):
        service.until(core_saved, 120)


def _switch(service: Service, *said: str) -> None:
    subprocess.run([service.python, "-m", "evermatter", "save-core", *said],
                   env={**service.environment, **service.settings}, check=True)


#: What the store says of the interval that the core's saves stand in.
STATUS = """
import json, os
from pathlib import Path
from evermatter import save_rebuild
print(json.dumps(save_rebuild.status(Path(os.environ["EVERMATTER_VAULT_PATH"]))))
"""


def _switched_back(service: Service, *commands: str) -> None:
    """Wait until the core may save again after an `off` of these commands. It ends the interval that one of them joined,
    and the core opens no other one before the rebuild has ended."""
    def may_open() -> bool:
        said = service.run(STATUS)
        return not said or (window := said["store"])["state"] == "completed" or (
            window["state"] == "open" and not {*commands} & {*window["commands"]})

    service.until(may_open, 120)


def _by_the_core(service: Service, command: str, save: Callable[[str], Any]) -> tuple[str, Any]:
    """The first of some saves that the core made: its number, in words for its text, and its answer. Python makes a save
    that the core gives back because the store is busy, or whose time ends before the core has the place of each page,
    so a busy machine gets another one."""
    for number in ("once", "twice", "three times", "four times", "five times", "six times"):
        before, answer = _made(service, command), save(number)
        _until_none_waits(service)
        if (now := _made(service, command) - before)["core"]:
            return number, answer
        assert {*now} <= {"boundary_busy", "turn_busy", "deadline", "looked_before", "unplaced"}, (now, service.tail())
    raise AssertionError(f"the core made no {command}: {service.tail()}")


def _settled(service: Service, page: str, text: str, key: str) -> dict:
    """The answer to a remark. The repeated call gets the one of a remark that waited in the queue first."""
    if (reply := _observe(service, page, text, key=key)).get("state") == "queued":
        _until_none_waits(service)
        reply = _observe(service, page, text, key=key)
    return reply


def _times(service: Service, page: str, text: str) -> int:
    """How often the page holds the text, as a reader sees it."""
    return service.mcp("read_page", {"page": page}, service.owner)["body"].count(text)


@pytest.mark.parametrize(("fault", "writer"), [
    ("gone", "python"), ("slow", "python"), ("lost", "core"), ("bad_frame", "python"),
])
def test_a_core_that_fails_in_a_save_costs_the_caller_only_time(service: Service, fault: str, writer: str) -> None:
    """Catches a save that is lost with its core, one that Python makes again after the core committed it, a stopped
    core that commits once it runs on, and a core that gets no saves any more."""
    page, text = service.pages[0], f"The invented pump met a core that was {fault}."
    _on_core(service, page)
    engine, before = service.pid("engine"), _made(service)
    (service.root / "fault").write_text(fault)

    began = time.monotonic()
    _observe(service, page, text)
    print(f"{fault}: answered after {time.monotonic() - began:.2f} s")

    if fault == "slow":
        try:
            os.kill(engine, signal.SIGCONT)
        except ProcessLookupError:  # the manager replaced it, as one that does not answer
            pass
    now = _made(service) - before
    assert (now["core"], sum(now.values())) == ((1, 1) if writer == "core" else (0, 1)), now
    if fault == "bad_frame":
        assert now == {"bad_frame": 1}
    _on_core(service, page)
    assert _times(service, page, text) == 1


def test_a_policy_that_changes_in_a_save_gives_the_save_to_python(service: Service) -> None:
    """Catches a page that the core stores under a policy that does not stand any more, a save that is lost or made twice
    where the core hands it back that late, and a changed policy that keeps every later save from the core."""
    page, text = service.pages[0], "The invented pump moved while its policy changed."
    _on_core(service, page)
    before = _made(service)
    (service.root / "fault").write_text("policy")
    _observe(service, page, text)
    assert _made(service) - before == {"conflict": 1}
    _on_core(service, page)
    assert _times(service, page, text) == 1
    # Python keeps every row of a vault with a scope (`save_targets.allowed`), and the tests below want rows of the core.
    (policy.governance_root(service.root / "vault") / "scopes/boathouse.yaml").unlink()
    _on_core(service, page)


@pytest.mark.parametrize(("gate", "reason"), [
    ("manifest", "activation_manifest"), ("catalog", "governance_catalog")])
def test_a_save_that_python_refuses_whatever_its_page_is_not_the_cores(service: Service, gate: str, reason: str) -> None:
    """Catches a page that the core saves while Python would refuse it, another answer than Python's own for it, and a
    refusal that keeps every later save from the core."""
    page, text = service.pages[1], f"The invented winch met a shut {gate}"
    _on_core(service, page)

    def asked(end: str) -> tuple[str, Counter[str]]:
        before = _made(service)
        result = result_of(service.post_mcp("add_observation", {
            "note": page, "category": "finding", "text": f"{text} {end}.",
            "unlinked_reason": "An invented remark stands alone."}, service.owner))
        # Python's save stops at the manifest with an error of the tool, which has a text and no fields.
        reply = result.get("structuredContent") or {"state": result["content"][0]["text"]}
        return (reply.get("error") or {}).get("code") or reply["state"], _made(service) - before

    refuses = service.root / "refuses"
    refuses.write_text(gate)
    try:
        said, made = asked("once")
        assert {*made} == {reason}, (said, made, service.tail())
        assert _times(service, page, text) == 0
        _switch(service, "off", "add_observation")
        assert asked("twice")[0] == said
    finally:
        refuses.unlink()
        _switch(service, "on", "add_observation")
    _until_none_waits(service)
    assert _times(service, page, text) == (2 if said == "queued" else 0)
    _on_core(service, page)


def test_the_core_saves_while_python_still_reads_its_corpus(service: Service) -> None:
    """Catches a person who waits after each start of the service until Python has read every page, which the core does not
    need, and a remark that stands twice because Python's own save of it was kept for later."""
    page, text = service.pages[1], "The invented winch met a corpus that nobody had read"
    _on_core(service, page)
    refuses = service.root / "refuses"
    refuses.write_text("corpus")
    try:
        before = _made(service)
        result = result_of(service.post_mcp("add_observation", {
            "note": page, "category": "finding", "text": f"{text}.",
            "unlinked_reason": "An invented remark stands alone."}, service.owner))
        assert not result.get("isError"), result
        assert _made(service) - before == {"core": 1}, service.tail()
        assert _times(service, page, text) == 1
    finally:
        refuses.unlink()
    _until_none_waits(service)
    assert _times(service, page, text) == 1


def test_an_edit_does_not_tell_the_title_of_a_page_that_the_owner_shut_out(service: Service) -> None:
    """Catches a core that still reads a link by the title of an excluded page: an edit then takes a guessed title for
    the text of the link, and the caller learns that the guess is right. Python saves while a folder is excluded, and the
    core again as soon as none is."""
    def edited(old: str, new: str) -> str:
        return str(service.mcp("edit_note", {
            "note": page, "action": "replace_text", "old_text": old, "new_text": new, "why": "An invented change.",
            "unlinked_reason": "An invented remark stands alone.",
        }, service.owner))

    hidden = created(service, "Night rota", "The invented rota starts at dusk.")["path"]
    page = created(service, "Open rota", "Signed as in [[Night rota]].")["path"]
    _on_core(service, page)
    before, words = _made(service, "edit_note"), ["Signed", "Inked", "Dated", "Counted", "Noted", "Sealed"]
    for old, new in itertools.pairwise(words):
        assert "STRING_NOT_FOUND" not in edited(f"{old} as in [[Night rota]]", f"{new} as in [[Night rota]]")
    now = _made(service, "edit_note") - before
    assert set(now) == {"core"}, f"control: the core reads the link by its title: {dict(now)}"
    rules = kbdir.managed_root(service.root / "vault") / access.ACCESS_FILENAME
    rules.write_text(f"excluded: [{hidden.removeprefix('Knowledge Base/')!r}]\n", encoding="utf-8")
    try:
        _settled(service, page, "The invented rota has a new rule.", "rota-rule")  # an edit waits until the notes are read again
        before = _made(service, "edit_note")
        assert "STRING_NOT_FOUND" in edited("Sealed as in [[Night rota]]", "Sealed by nobody")
        for old, new in itertools.pairwise(["Sealed", "Stamped", "Folded", "Filed"]):
            changed = edited(f"{old} as in", f"{new} as in")
            assert "STRING_NOT_FOUND" not in changed and "Night rota" not in changed, changed
        now = _made(service, "edit_note") - before
        assert now["excluded_pages"] and not now["core"], dict(now)
    finally:
        rules.unlink()
    _on_core(service, service.pages[0])


def test_saves_stop_waiting_for_a_core_that_hangs(service: Service) -> None:
    """Catches a hung core that costs each save its whole wait until the manager replaces it, saves that never go back to
    the core afterwards, and a save that is made twice or lost.

    The metric counts each try of a save, and not the save. A save that Python has to refuse too, before it stores
    anything, waits in the queue and counts again at its turn, so the queue has to explain each count above four."""
    page, texts = service.pages[0], [f"The invented pump waited {number} times for a core that hangs." for number in range(4)]
    _on_core(service, page)
    engine, before, waited, queued = service.pid("engine"), _made(service), len(_queue(service)), len(_queued_for(service))
    took = []
    os.kill(engine, signal.SIGSTOP)
    for text in texts:
        began = time.monotonic()
        _observe(service, page, text)
        took.append(f"{time.monotonic() - began:.2f}")
    _until_none_waits(service, 120)  # a save that waits behind another one counts only at its turn
    now, turns = _made(service) - before, sum(attempts for _, attempts in _queue(service)[waited:])
    print(f"while the core hangs: answered after {took} s, {dict(now)}, queued for {_queued_for(service)[queued:]}, {turns} turns")
    _on_core(service, page)
    assert service.pid("engine") != engine
    assert {text: _times(service, page, text) for text in texts} == dict.fromkeys(texts, 1)
    assert 4 <= sum(now.values()) <= 4 + turns, (now, turns)
    # The manager may have replaced the core after its first time-out. After the second one no save waits for it.
    assert now["engine_timeout"] < 2 or now["engine_timeout"] == 2 and now["core_silent"], now


#: What a commit moves in the store: how many the core has made, and the revision.
MOVED = """
import json, os, sqlite3
from pathlib import Path
from evermatter.collection_store import connection
store = sqlite3.connect(connection.store_path(Path(os.environ["EVERMATTER_VAULT_PATH"])))
print(json.dumps(store.execute("SELECT (SELECT value FROM store_meta WHERE key = 'core.commits'), revision FROM store_mode").fetchone()))
"""
#: Whether another process has a transaction open that writes to the store.
WRITING = """
import json, os, sqlite3
from pathlib import Path
from evermatter.collection_store import connection
store = sqlite3.connect(connection.store_path(Path(os.environ["EVERMATTER_VAULT_PATH"])), timeout=0, isolation_level=None)
try:
    store.execute("BEGIN IMMEDIATE")
except sqlite3.OperationalError as error:
    print(json.dumps(str(error)))
else:
    store.execute("ROLLBACK")
    print(json.dumps("nobody writes"))
"""


def test_a_core_that_the_service_cannot_stop_saves_nothing_once_the_service_is_gone(service: Service) -> None:
    """Catches a save that nobody follows, and that the next service makes a second time, because its caller was told that
    it waits in the queue. The core stands in the middle of its transaction, the service can neither close nor kill it and
    shuts down, and then the core runs on."""
    page, text, key = service.pages[0], "The invented pump met a core that nobody could stop.", "pump-unstoppable"
    _on_core(service, page)
    engine, unkillable = service.pid("engine"), service.root / "unkillable"
    unkillable.touch()
    (service.root / "fault").write_text("stuck")
    try:
        said = service.mcp("add_observation", {
            "note": page, "category": "finding", "text": text, "unlinked_reason": "An invented remark stands alone.",
        }, service.owner, key=key)
        assert said.get("state") == "queued", said

        service.process.kill()  # the manager, which would start the worker again
        service.process.wait()
        for pid in service.left():
            if pid != engine:
                os.kill(pid, signal.SIGTERM)
        ends = time.monotonic() + 120
        while service.left() != [engine] and time.monotonic() < ends:
            time.sleep(0.1)
        assert service.left() == [engine], "the service did not end beside a core that it cannot stop"
        assert service.run(WRITING) == "database is locked", "control: the core stands in no transaction"

        before = service.run(MOVED)
        os.kill(engine, signal.SIGCONT)
        ends = time.monotonic() + 30
        while service.left() and time.monotonic() < ends:
            time.sleep(0.1)
        assert (service.left(), service.run(MOVED)) == ([], before), "the core outlives its service, or saved without it"
    finally:
        unkillable.unlink()
        (service.root / "fault").unlink(missing_ok=True)
        service.stop()
    _on_core(service, page)
    _until_none_waits(service, 120)
    assert _times(service, page, text) == 1
    _observe(service, page, text, key)
    _until_none_waits(service)
    assert _times(service, page, text) == 1


def test_saves_while_the_core_is_restarted_are_each_made_once(service: Service) -> None:
    """Catches a save that a restart of the core loses, doubles or leaves without an answer at any other point."""
    _on_core(service, service.pages[1])
    texts = {f"The invented winch turned {number:02d} times.": service.pages[number % 3] for number in range(24)}
    before, queued = _made(service), len(_queued_for(service))
    with ThreadPoolExecutor(4) as callers:
        waiting = [callers.submit(_observe, service, page, text, f"winch-{index}")
                   for index, (text, page) in enumerate(texts.items())]
        for done, one in enumerate(waiting):
            one.result(120)
            if done in (3, 9, 15):
                service.until(lambda: service.pid("engine") is not None, 60)
                os.kill(service.pid("engine"), signal.SIGKILL)
    _until_none_waits(service, 120)  # a save with a receipt is late, and only one that never comes is lost
    now = _made(service) - before
    print(f"while the core was restarted: {dict(now)}, queued for {_queued_for(service)[queued:]}")
    assert {text: _times(service, page, text) for text, page in texts.items()} == dict.fromkeys(texts, 1)
    assert sum(now.values()) > now["core"], now
    _on_core(service, service.pages[1])


def test_the_core_answers_a_repeated_call_with_its_own_save(service: Service) -> None:
    """Catches a public key that the core's save does not keep: the client's retry then saves a second time."""
    page = service.pages[1]
    _on_core(service, page)
    number, first = _by_the_core(service, "add_observation", lambda number: _settled(
        service, page, f"The invented winch has a new rope {number}.", f"winch-rope-{number}"))
    text, key, made = f"The invented winch has a new rope {number}.", f"winch-rope-{number}", _made(service)["core"]
    assert _observe(service, page, text, key=key) == {**first, "replayed": True}
    refused = service.post_mcp("add_observation", {
        "note": page, "category": "finding", "text": "Another remark.", "unlinked_reason": "It stands alone."},
        service.owner, key=key)
    assert "IDEMPOTENCY" in refused.text, refused.text
    assert (_made(service)["core"], _times(service, page, text)) == (made, 1)


def test_words_that_a_carriage_return_breaks_are_refused_and_kept(service: Service) -> None:
    """Catches a core that ends at a carriage return without a line feed in the words of a remark, one that saves what
    Python refuses, and a page that takes no remark from the core after that."""
    page = created(service, "Tarred rope", "The invented rope is green.")["path"]

    def on_the_disk() -> bytes:
        return (service.root / "vault" / page).read_bytes()

    _on_core(service, page)
    engine, before = service.pid("engine"), _made(service)
    refused = service.mcp("add_observation", {
        "note": page, "category": "finding", "text": "The invented rope was tarred.\rIt smells of tar.",
        "as_of": "2026-03-04", "unlinked_reason": "An invented remark stands alone."}, service.owner)["error"]
    assert (refused["code"], refused["diagnostics"]["kept_state"]) == ("AMBIGUOUS_SEMANTIC_UNIT_CONTENT", "kept"), refused
    assert not (_made(service) - before)["core"]

    asked = on_the_disk().count(b"core was asked")
    _on_core(service, page)
    service.until(lambda: on_the_disk().count(b"core was asked") > asked, 60)
    assert b"tar." not in on_the_disk() and b"\r" not in on_the_disk()
    assert service.pid("engine") == engine, service.tail()


def _error(reply: dict) -> str | None:
    return (reply.get("error") or {}).get("code")


def test_what_a_caller_says_of_the_version_it_read_is_checked(service: Service) -> None:
    """Catches a save that the core makes over a newer page, and a text that nobody reviewed, because the words of the
    public tool do not say which version or draft the caller meant."""
    page = created(service, "Guarded pier", "The invented pier is green.")["path"]
    _on_core(service, page)
    units = service.mcp("read_page", {"page": page, "part": "units"}, service.owner)

    def edit(new: str, seen: str) -> dict:
        return service.post_rest("edit_memory", {"path": page, "why": "An invented check.", "operation": {
            "kind": "replace_string", "old_string": "is green", "new_string": new, "expected_hash": seen}}).json()

    def observed(seen: str) -> dict:
        return service.post_rest("observe_memory", {
            "operation": "update", "path": page, "unit_ref": units["units"][0]["unit_ref"],
            "content": "The invented pier is short.", "expected_hash": seen}).json()

    old = "0" * 64
    before = _made(service, "edit_note")
    assert _error(edit("is red", old)) == "STALE_EDIT", service.tail()
    assert _error(observed(old)) == "STALE_PARENT_HASH", service.tail()
    assert _error(edit("is blue", units["content_hash"])) is None, service.tail()
    assert "is blue" in page_of(service, page)["body"]
    assert _made(service, "edit_note") - before == {"args_unported": 3}

    # A weak relation asks for a review, so the preview says the token that binds the draft.
    note = {"title": "Reviewed quay", "type": "insight"}
    text = ("# Reviewed quay\n\n## Observations\n\n- [operating constraint] The invented quay is {}.\n"
            f"\n## Relations\n\n- mentions [[{page.removesuffix('.md')}]]\n")
    shown = service.mcp("create_note", {**note, "content": text.format("green"), "preview": True}, service.owner)
    review = shown["review_token"]
    before = _made(service, "create_note")
    unread = {**note, "content": text.format("red").partition("\n## Relations")[0],
              "unlinked_reason": "An invented remark stands alone.", "review": review}
    changed = service.mcp("create_note", unread, service.owner)
    assert _error(changed) == "DRAFT_HASH_MISMATCH", changed
    assert _error(service.mcp("create_note", {**note, "content": text.format("green"), "review": review}, service.owner)) is None
    assert _made(service, "create_note") - before == {"args_unported": 2}


def test_the_advice_of_a_note_names_the_tool_of_the_app_that_saved_it(service: Service) -> None:
    """Catches advice that names a tool the asking app does not have, because another app saved a note before it."""
    _on_core(service, created(service, "Advised pier", "The invented pier is green.")["path"])

    def advised(title: str, *, listed: bool) -> str:
        note = {"title": title, "unlinked_reason": "An invented remark stands alone.",
                "content": f"# {title}\n\n## Observations\n\n- [operating constraint] The {title.lower()} is green.\n"}
        before = _made(service, "create_note")
        if listed:
            reply = service.mcp("create_note", {**note, "type": "insight"}, service.owner)
        else:
            reply = service.post_rest("remember", {**note, "note_type": "insight"}).json()
        assert _made(service, "create_note") - before == {"core": 1}, (reply, _by_writer(service, "create_note"))
        return json.dumps(reply)

    listed, grouped = "inspect_memory(operation='connections.suggest_relations')", "connect_memory(operation='suggest-relations')"
    for title, is_listed in (("North berth", True), ("South berth", False), ("East berth", True)):
        # A service that is short of time leaves the advice out, and says so.
        said = next((said for turn in range(10) if "advice_skipped" not in (said := advised(f"{title} {turn}", listed=is_listed))), "skipped")
        assert (listed in said, grouped in said) == (is_listed, not is_listed), said


def test_a_kept_edit_that_is_sent_again_is_held_to_the_page_that_it_was_kept_on(service: Service) -> None:
    """Catches a redeem whose guard the core never hears of, so it lands over what somebody saved in the meantime.

    A service that has too little time to read the page as it keeps the edit keeps no guard, and then Python refuses each
    redeem of it, with the core and without."""
    page = created(service, "Kept berth", "The invented berth is green.")["path"]
    _on_core(service, page)
    unit = service.mcp("read_page", {"page": page, "part": "units"}, service.owner)["units"][0]["id"]
    kept = service.mcp("edit_note", {
        "note": page, "action": "edit_observation", "observation": "zzzzzzz.zzzz", "text": "The invented berth is short.",
        "why": "An invented check."}, service.owner)
    assert _error(kept) == "UNIT_NOT_FOUND", kept
    before = _made(service, "edit_note")
    saved = service.mcp("manage_memory", {"operation": "review.redeem_save", "arguments": {
        "ref": kept["error"]["kept"]["ref"], "overrides": {"observation": unit}}}, service.owner)
    assert _error(saved) is None and "The invented berth is short." in page_of(service, page)["body"], saved
    assert _made(service, "edit_note") - before == {"args_unported": 1}


def _save_from_the_queue(service: Service, page: str, text: str, stops: str) -> Counter[str]:
    """Save a text once through the queue, and count who made or gave back a save meanwhile."""
    before, worker, logged = _made(service), service.pid("worker"), _logged(service, page)
    leases = Path(service.environment["EVERMATTER_WRITER_LEASE_STATE_DIR"])
    with VaultMutationCoordinator(leases, service.root / "vault").lock_path.open("rb+") as boundary:
        fcntl.flock(boundary, fcntl.LOCK_EX)
        reply = service.mcp("add_observation", {
            "note": page, "category": "finding", "text": text, "unlinked_reason": "An invented remark stands alone.",
        }, service.owner)
        assert reply.get("state") == "queued", reply
        # The queue's own turn meets the busy store too, and has to wait for the next one, which finds the store free.
        # One turn waits for the store several times, so a slow machine needs more than a minute for it.
        service.until(lambda: (last := _queue(service)[-1])[0] == "queued" and last[1], 180)
        if stops != "nowhere":
            (service.root / "fault").write_text(stops)
    if stops != "nowhere":
        service.until(lambda: service.pid("worker") not in (None, worker), 60)
    service.until(lambda: _queue(service)[-1][0] not in ("queued", "applying"), 120)
    assert _queue(service)[-1][0] == "applied"
    made = _made(service) - before
    assert _times(service, page, text) == 1
    assert _logged(service, page) == logged + 1, "the log of the saves hears of each save once"
    return made


@pytest.mark.parametrize("stops", ["nowhere", "before", "after"])
def test_a_queued_save_is_made_once_by_the_core(service: Service, stops: str) -> None:
    """Catches a queued save that is given up because its first turn met a busy store, and one that the service makes a
    second time, or not at all, when its worker stopped right before or right after the core's commit."""
    page, text = service.pages[1], f"The invented winch waited in the queue and the worker stopped {stops}."
    _on_core(service, page, EVERMATTER_BUSY_INTAKE_AFTER_SECONDS="2")
    now = _save_from_the_queue(service, page, text, stops)
    if stops != "nowhere":
        return
    # What the core gives back while it is busy.
    assert now.pop("core", 0) == 1 and {*now} <= {"boundary_busy", "looked_before"}, (now, service.tail())


#: What the store, its two chains and the files of its pages say about themselves. A file shows the stored relations of
#: its page after the text.
CHECK = """
import hashlib, json, os
from contextlib import closing
from pathlib import Path
from evermatter.collection_store import chain, connection
from evermatter.governance import receipts
from evermatter.governance.principal import library_scope
from evermatter.vault_store.relationship_files import projection_lines, splice_block

vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
with library_scope(), closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
    pages = store.execute("SELECT path, body, sha256 FROM store_pages").fetchall()
    receipted = receipts.verify_chain(vault)
    print(json.dumps({
        "integrity": [row[0] for row in store.execute("PRAGMA integrity_check")],
        "references": len(store.execute("PRAGMA foreign_key_check").fetchall()),
        "records": chain.verify_store_chain(store)[0] >= 0,
        "receipts": [receipted["valid"], receipted["issues"]],
        "hashes": [path for path, body, stored in pages if hashlib.sha256(bytes(body)).hexdigest() != stored],
        "files": [path for path, body, _ in pages
                  if (vault / path).read_bytes() != splice_block(bytes(body), projection_lines(store, path))],
        "owed": store.execute("SELECT count(*) FROM store_projection_queue").fetchone()[0],
        "pages": len(pages)}))
"""


def test_python_saves_on_where_the_core_stopped(service: Service) -> None:
    """The takeover drill. Catches a page, a row, a chain or an episode that one writer leaves so that the other cannot
    go on from it, and a call whose key the other writer does not know."""
    moored: list[str] = []

    def moor(buoy: str, **more: object) -> None:
        reply = _confirmed(lambda: service.mcp("add_record", {
            "collection": "Invented moorings", "why": "An invented round.", "item": {"buoy": buoy, "tons": 3}, **more,
        }, service.owner, key="moor-" + buoy.replace(" ", "-")))
        assert "error" not in reply, (reply["error"], service.tail())
        moored.append(buoy)

    def recap(summary: str, **more: object) -> str:
        """The episode of a save, which a slow machine queues first."""
        def sent() -> dict:
            return service.mcp("save_episode", {
                "subject": "Tiller care", "summary": summary, "worked_on": ["Opened the oil"], **more,
            }, service.owner, key=summary.lower().replace(" ", "-"))

        if (reply := _confirmed(sent)).get("state") == "queued":
            _until_none_waits(service)
            reply = _confirmed(sent)
        assert "episode" in reply, (reply, service.tail())
        return reply["episode"]

    def creaked(number: str) -> dict:
        return _settled(service, page, f"The invented tiller creaked {number}.", f"tiller-creaked-{number}")

    page = service.pages[2]
    _on_core(service, page)
    heard, made = _by_the_core(service, "add_observation", creaked)
    _, episode = _by_the_core(service, "save_episode", lambda number: recap(f"Oiled the invented tiller {number}"))
    before = _made(service, "add_record")
    moor("red", new_collection={"natural_key": ["buoy"]})  # Python's, with the store to itself, so the core closes
    _until_none_waits(service)
    assert {*(_made(service, "add_record") - before)} == {"collection_shape"}
    _by_the_core(service, "add_record", lambda number: moor(f"green {number}"))

    kept, worker, began = _made(service), service.pid("worker"), time.monotonic()
    _switch(service, "off")
    assert creaked(heard) == {**made, "replayed": True}
    _observe(service, page, "The invented tiller was oiled.")
    print(f"switched off: Python answered within {time.monotonic() - began:.1f} s of the command")
    assert recap("Oiled it twice", episode=episode) == episode
    _observe(service, page, "The invented tiller is quiet.")
    moor("white")
    assert _made(service) == kept, "a command that is off is still counted, so its saves still reach the route"
    assert service.pid("worker") == worker

    _switch(service, "on", "add_observation", "save_episode", "add_record")
    _on_core(service, page)
    _observe(service, page, "The invented tiller creaks again.")
    _by_the_core(service, "add_record", lambda number: moor(f"black {number}"))
    held = service.mcp("query_records", {"collection": "Invented moorings"}, service.owner)["rows"]
    assert sorted(row["buoy"] for row in held) == sorted(moored)
    assert recap("Oiled it a third time", episode=episode) == episode
    _until_none_waits(service)
    for text in (f"creaked {heard}.", "was oiled.", "is quiet.", "creaks again."):
        assert _times(service, page, f"The invented tiller {text}") == 1, text

    found = {}

    def written() -> bool:
        found.update(service.run(CHECK))
        return found["owed"] == 0

    service.until(written, 60)
    assert found.pop("pages") > 4
    assert found == {"integrity": ["ok"], "references": 0, "records": True, "receipts": [True, []], "hashes": [],
                     "files": [], "owed": 0}


def test_the_reminder_after_a_pause_comes_once_whoever_makes_the_saves(service: Service) -> None:
    """Catches a reminder that is lost with the pause because the core made the first save after it, and one that comes
    again because the save before was the other writer's."""
    page, numbers, pauses = service.pages[1], itertools.count(1), itertools.count(1)

    def saved(command: str, **more: object) -> tuple[str, bool]:
        """Who made one save of this command, and whether its answer has the reminder."""
        before, number = _made(service, command)["core"], next(numbers)
        if command == "add_record":
            reply = service.mcp("add_record", {"collection": "Invented floats", "why": "An invented round.",
                                               "item": {"float": f"number {number}"}, **more}, service.owner)
            assert "error" not in reply, (reply, service.tail())
        else:
            reply = _observe(service, page, f"The invented winch turned {number} times.")
        said = f"{reply.get('next_action')} {reply.get('capture_next')}"
        return "core" if _made(service, command)["core"] > before else "Python", CAPTURE_SWEEP_NEXT in said

    def told(command: str, by: str, *, paused: bool) -> None:
        """Save until this writer makes a save. A save that goes back to the other one has the same reminder or none."""
        def made() -> bool:
            if paused:
                (service.root / "pauses").write_text(str(next(pauses)))
            writer, is_reminded = saved(command)
            assert is_reminded == paused, (command, writer, service.tail())
            return writer == by

        service.until(made, 60)

    _on_core(service, page)
    saved("add_record", new_collection={"natural_key": ["float"]})
    for command in ("add_observation", "add_record"):
        told(command, "core", paused=True)
        told(command, "core", paused=False)
    _switch(service, "off")
    told("add_observation", "Python", paused=False)
    told("add_observation", "Python", paused=True)
    told("add_record", "Python", paused=False)
    _switch(service, "on", "add_observation", "add_record")
    told("add_observation", "core", paused=False)
    told("add_record", "core", paused=True)


#: The files of refused rows whose classes the store has marked as unknown.
REFUSED = """
import json, os, sqlite3
from pathlib import Path
from evermatter.collection_store import connection
store = sqlite3.connect(f"file:{connection.store_path(Path(os.environ['EVERMATTER_VAULT_PATH']))}?mode=ro", uri=True)
print(json.dumps([path for (path,) in store.execute(
    "SELECT p.path FROM projection_state p JOIN sensitivity_items i ON i.key = p.path JOIN sensitivity_support s "
    "USING (item_id) WHERE p.kind = 'held' AND i.retired = 0 AND s.basis = 'own' AND s.class = '?unknown'")]))
"""


def test_the_file_of_a_refused_row_leaves_the_notes_to_the_core(service: Service) -> None:
    """Catches a vault in which one refused row gives every later note to Python, and a note that the core saves though
    Python may refuse all notes, because nobody can read the file of that row. A header with two ids can be read."""
    def moor(buoy: str, tons: object, **more: object) -> dict:
        return service.mcp("add_record", {"collection": "Invented lockers", "why": "An invented round.",
                                          "item": {"buoy": buoy, "tons": tons}, **more}, service.owner)

    def remark(text: str) -> tuple[str | None, Counter[str]]:
        """The code of the refusal, and who made the save or gave it back."""
        before = _made(service)
        while True:
            result = result_of(service.post_mcp("add_observation", {
                "note": service.pages[0], "category": "finding", "text": text,
                "unlinked_reason": "An invented remark stands alone."}, service.owner))
            # An error of the tool has a text and no fields.
            reply = result.get("structuredContent") or {"error": {"code": result["content"][0]["text"]}}
            if not (reply.get("error") or {}).get("retryable"):
                return (reply.get("error") or {}).get("code"), _made(service) - before

    _on_core(service, service.pages[0])
    first = moor("first buoy", 3, new_collection={"natural_key": ["buoy"]})
    assert "error" not in first, (first, service.tail())
    assert "error" in moor("second buoy", "many")
    service.until(lambda: service.run(REFUSED), 60)
    _on_core(service, service.pages[0])

    (path,) = service.run(REFUSED)
    file = service.root / "vault" / path
    service.until(file.exists, 60)
    whole = file.read_bytes()
    ids = "".join(f"evermatter_id: 00000000-0000-4000-8000-00000000000{number}\n" for number in (1, 2))
    try:
        file.write_bytes(whole.replace(b"---\n", f"---\n{ids}".encode(), 1))
        assert file.read_bytes() != whole
        assert remark("The invented locker was opened.") == (None, {"core": 1}), service.tail()
        file.write_bytes(whole + b"\xff")
        code, made = remark("The invented locker was shut.")  # a remark that stands already makes no save
        print("Python answers a note beside a torn file with", code, made)
        assert made["page_unported"] and not made["core"], (code, made)
    finally:
        file.write_bytes(whole)
    _on_core(service, service.pages[0])


@pytest.mark.parametrize(("point", "title", "code"), [
    ("title", "Invented berths", "AMBIGUOUS_COLLECTION"), ("involvement", "Invented slips", "AUTOMATIC_FIELDS_REFUSED")])
def test_what_changes_beside_the_store_in_a_save_gives_the_row_to_python(
    service: Service, point: str, title: str, code: str,
) -> None:
    """Catches a row that lands in one of two collections of the same title, a field that is added unasked right after
    the owner has turned that down, and such a change that keeps every later row from the core.

    It is the last test, because its collection of files lies in the vault for a moment, and the drill above wants every
    file of the vault to be the store's."""
    fault, numbers, saved, found = service.root / "fault", itertools.count(1), [], {}

    def moor(item: dict | None = None, **more: object) -> dict:
        buoy = f"buoy {next(numbers)}"
        reply = service.mcp("add_record", {"collection": title, "why": "An invented round.",
                                           "item": {"buoy": buoy, "tons": 3, **(item or {})}, **more}, service.owner)
        if "error" not in reply:
            saved.append(buoy)
        return reply

    def by_core() -> bool:
        before = _made(service, "add_record")["core"]
        reply = moor()
        assert "error" not in reply, (reply, service.tail())
        return _made(service, "add_record")["core"] > before

    def refused() -> bool:
        """Whether the row met the change. A core that gives it back earlier, for a page of the collection that is not
        written yet, leaves the fault for the next row.

        The service puts the path of a collection for its title before the save, so a title that is taken later changes
        nothing for such a row. A row that may start its collection keeps the title until the save."""
        before, field = _made(service, "add_record"), f"mast_{len(saved)}"
        fault.write_text(point)
        reply = moor({field: 2}, options={"new_fields": [field]}) if point == "involvement" else moor(
            new_collection={"natural_key": ["buoy"]})
        if "error" not in reply:
            assert fault.exists(), (f"saved over the change of the {point}", reply, _made(service, "add_record") - before)
            time.sleep(1)
            return False
        found.update(code=reply["error"]["code"], made=_made(service, "add_record") - before)
        return True

    _on_core(service, service.pages[0])
    first = moor(new_collection={"natural_key": ["buoy"]})
    assert "error" not in first, (first, service.tail())
    service.until(by_core, 60)
    try:
        service.until(refused, 60)
    finally:
        fault.unlink(missing_ok=True)
        shutil.rmtree(service.root / "vault/Knowledge Base/Records/Odd shelf", ignore_errors=True)
        service.run("from evermatter import prominence; prominence.write_prominence('balanced'); print('true')")
    assert found == {"code": code, "made": {"conflict": 1}}

    service.until(by_core, 60)
    service.until(lambda: sorted(row["buoy"] for row in service.mcp(
        "query_records", {"collection": title, "limit": 100}, service.owner)["rows"]) == sorted(saved), 60)


@pytest.mark.parametrize("point", ["policy", "access", "registry"])
def test_what_decides_of_a_row_and_changes_in_its_save_gives_the_row_to_python(service: Service, point: str) -> None:
    """Catches a row that the core stores by a policy, by rules about folders or by a registry that does not stand any more,
    one that is lost or made twice then, and such a change that keeps every later row from the core."""
    fault, root, numbers, saved = service.root / "fault", service.root / "vault", itertools.count(1), []
    managed = kbdir.managed_root(root)
    file = {"policy": policy.governance_root(root) / "scopes/boathouse.yaml", "access": managed / access.ACCESS_FILENAME,
            "registry": managed / "_Schema/boathouse.yaml"}[point]

    def moor(**more: object) -> Counter[str]:
        """Who made the row or gave it back."""
        before, buoy = _made(service, "add_record"), f"{point} buoy {next(numbers)}"
        reply = service.mcp("add_record", {"collection": "Invented piers", "why": "An invented round.",
                                           "item": {"buoy": buoy, "tons": 3}, **more}, service.owner)
        assert "error" not in reply, (reply, service.tail())
        saved.append(buoy)
        return _made(service, "add_record") - before

    def met() -> dict[str, int] | None:
        """How the row that met the change was made. A core that gives a row back earlier leaves the fault for the next."""
        fault.write_text(point)
        made = moor()
        return None if fault.exists() else dict(made)

    _on_core(service, service.pages[0])
    moor(new_collection={"natural_key": ["buoy"]})
    service.until(lambda: moor()["core"], 60)
    found: list[dict[str, int]] = []
    try:
        service.until(lambda: found.extend(filter(None, [met()])) or found, 60)
        assert file.exists()
    finally:
        fault.unlink(missing_ok=True)
        file.unlink(missing_ok=True)
    assert found == [{"conflict": 1}]
    service.until(lambda: moor()["core"], 60)
    service.until(lambda: sorted(row["buoy"] for row in service.mcp(
        "query_records", {"collection": "Invented piers", "limit": 100}, service.owner)["rows"]
        if row["buoy"].startswith(point)) == sorted(saved), 60)


def test_a_row_of_a_collection_that_is_kept_in_files_is_pythons(service: Service) -> None:
    """Catches a row that the core puts into the store for a collection whose rows are files, and one that it saves past
    the number of files that a reader of the folder takes."""
    folder = kbdir.managed_root(service.root / "vault") / "Records/Kept shelf"
    (folder / "Items").mkdir(parents=True)
    text = SHELF.replace("Invented berths", "Invented racks").replace("000000000209", "000000000210")
    (folder / "_collection.md").write_text(text, encoding="utf-8")

    def moor(buoy: str) -> tuple[str | None, Counter[str]]:
        before = _made(service, "add_record")
        reply = service.mcp("add_record", {
            "collection": "Invented racks", "why": "An invented round.", "item": {"buoy": buoy}}, service.owner)
        return (reply.get("error") or {}).get("code"), _made(service, "add_record") - before

    _on_core(service, service.pages[0])
    try:
        code, made = moor("first buoy")
        print("a row in a file is made by", made)
        assert code is None and made["core"] == 0 < sum(made.values()), (code, made, service.tail())
        assert len([*(folder / "Items").glob("*.md")]) == 1
        for number in range(record_formats._MAX_ITEM_FILES - 1):
            (folder / "Items" / f"note {number}.txt").touch()
        code, made = moor("second buoy")
        assert code == "COLLECTION_ITEM_LIMIT" and made["core"] == 0 < sum(made.values()), (code, made, service.tail())
        assert len([*(folder / "Items").glob("*.md")]) == 1
    finally:
        shutil.rmtree(folder)
    _on_core(service, service.pages[0])


def test_a_row_with_a_link_by_title_is_the_cores(service: Service) -> None:
    """Catches a row that is left to Python, or that keeps its link as bare words, because the core is asked without the
    files that a title may name at first."""
    vault, title, numbers = service.root / "vault", "Invented gangways", itertools.count(1)
    _on_core(service, service.pages[0])
    page = service.mcp("read_page", {"page": service.pages[0]}, service.owner)
    text = SHELF.replace("Invented berths", title).replace("000000000209", "000000000211")
    text = text.replace("strategy: markdown-items", "strategy: sqlite").replace("  fields:\n", "  fields:\n    home: {type: link}\n")
    made = service.mcp("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": (kbdir.managed_root(vault) / f"Records/{title}/_collection.md").relative_to(vault).as_posix(),
        "manifest_text": text, "scaffold": True, "why": "An invented round."}}, service.owner)
    assert "error" not in made, (made, service.tail())

    def by_core(home: str) -> bool:
        before = _made(service, "add_record")["core"]
        reply = service.mcp("add_record", {"collection": title, "why": "An invented round.", "item": {
            "buoy": f"gangway {next(numbers)}", "home": home}}, service.owner)
        assert "error" not in reply and "links_without_page" not in reply, (reply, service.tail())
        return _made(service, "add_record")["core"] > before

    with _telling_writers(service, "add_record"):
        for home in (page["ref"], f"[[{page['title']}]]"):
            service.until(lambda home=home: by_core(home), 60)
    rows = service.mcp("query_records", {"collection": title, "limit": 100}, service.owner)["rows"]
    assert len(rows) >= 2 and len({json.dumps(row["home"]) for row in rows}) == 1, rows


POOLED = """
import json, os
from pathlib import Path
from evermatter import original_pool
print(json.dumps(original_pool.enabled(Path(os.environ["EVERMATTER_VAULT_PATH"]))))
"""


def test_a_protected_original_is_not_its_writable_page(service: Service) -> None:
    """Only the text file is protected. Compare Python's refusal to the switched route and check both paths."""
    root = service.root / "vault"
    folder = kbdir.managed_root(root) / "Evidence/Harbor watch/Lamp logs"
    rules = kbdir.managed_root(root) / access.ACCESS_FILENAME
    args = {"scope": "Harbor watch", "category": "Lamp logs", "name": "order.txt", "text": "Six coils.\n"}
    _switch(service, "on", "add_observation")
    _on_core(service, service.pages[0])
    rules.write_text("readonly: ['Evidence/Harbor watch/Lamp logs/order.txt']\n", encoding="utf-8")
    try:
        _switch(service, "off", "save_evidence")
        python = service.mcp("save_evidence", args, service.owner)
        assert python["error"]["code"] == "READONLY_PROTECTED", python
        _switched_back(service, "save_evidence")
        _switch(service, "on", "save_evidence")
        before = _made(service, "save_evidence")
        reply = service.mcp("save_evidence", args, service.owner)
        assert reply["error"]["code"] == python["error"]["code"], reply
        # A new vault keeps its originals in a pool. The core writes none there, so it gives the save back before it asks
        # for a permission. `test_connector_boundary` asks for both paths.
        assert service.run(POOLED) is True
        assert _made(service, "save_evidence") - before == Counter(registry_skew=1)
        assert not (folder / "order.txt").exists() and not (folder / "order.txt.md").exists()
    finally:
        rules.unlink()
        _switch(service, "on", "save_evidence")


#: Two changes of each settings file, by the name that the service counts it under.
SETTINGS = {
    "involvement": ({"involvement": "light"}, {"involvement": "maximal"}),
    "time_zone": ({"time_zone": "America/New_York"}, {"time_zone": "Europe/Tallinn"}),
    "reporting_detail": tuple({"reporting_detail": value} for value in reporting_detail.CHOICES),
    "permission": ({"link_suggestions": "off"}, {"link_suggestions": "advisory"}),
    "notice": ({"notices": {"activation-naming": "quiet"}}, {"notices": {"activation-naming": "off"}}),
}


def test_the_settings_of_the_person_are_changed_by_the_core(service: Service) -> None:
    """Catches a setting that the service never asks the core for, a file that is not the one of Python, and a reader that
    goes on with the earlier value."""
    _on_core(service, service.pages[0])

    asked = itertools.count()

    def call(**arguments: Any) -> dict[str, Any]:
        # Without a key of its own, an equal call within some minutes is a retry and gets the first answer again.
        key = f"invented-setting-{next(asked)}" if arguments else None
        reply = service.mcp("memory_settings", arguments, service.owner, key=key)
        assert "error" not in reply, (reply, service.tail())
        return {setting["name"]: setting["value"] for setting in reply["settings"]}

    def counts(metric: str, label: str) -> Counter[tuple[str, str]]:
        return Counter({(said["operation"], said.get(label, "core")): entry["value"]
                        for entry in service.get("/metrics.json").json()["counters"]
                        if entry["name"] == metric and (said := entry["labels"])["command"] in save_settings.COMMANDS})

    def shows(shown: dict[str, Any], change: dict[str, Any]) -> bool:
        (name, given), = change.items()
        return shown[name].items() >= given.items() if isinstance(given, dict) else shown[name] == given

    assert not counts(save_route.SAVES_METRIC, "reason")  # the switch is off
    _switch(service, "on", *save_settings.COMMANDS)
    try:
        for change in itertools.chain(*(changes * 3 for changes in SETTINGS.values())):
            assert shows(call(change=change), change) and shows(call(), change), change
        made, back = counts(save_route.SAVES_METRIC, "reason"), counts(save_route.READ_BACK_METRIC, "found")
        # The first change of a file that is not there, and one that waits too long on a busy machine, are Python's.
        assert {operation for (operation, by), count in made.items() if by == "core" and count} == {*SETTINGS}, (made, service.tail())
        assert {found for _, found in back} == {save_settings.EQUAL}, back
        assert sum(back.values()) == sum(count for (_, by), count in made.items() if by == "core") >= 15, made
    finally:
        _switch(service, "off", *save_settings.COMMANDS)
    call(change={"involvement": "balanced"})
    call(reset=["notices", "time_zone", "reporting_detail", "link_suggestions"])
    assert counts(save_route.SAVES_METRIC, "reason") == made  # Python alone again

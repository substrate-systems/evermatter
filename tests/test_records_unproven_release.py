"""A read whose release policy or Access rules the bounded check cannot prove answers on its own snapshot.

OpenSpec serve-records-reads-from-the-last-commit, task 4.6 and design D4. Such a read once queued for the store
thread. It now decides under the whole policy and Access state that the store thread uses, and its release rechecks
them in two phases: a walk of the policy files and a read of the Access file through its stat-keyed cache before the
receipt, then a fixed set of stats inside the receipt's transaction. Each case compares the snapshot route with the
queue, or shows that a change after the decision withholds the page. Invented names only.
"""

from __future__ import annotations

import os
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_collection_field_admission import GUEST
from test_collection_store_migration import env as env  # noqa: F401  (the pytest fixture)
from test_collection_store_service import KEY, OWNER, call, runtime
from test_collection_store_service import service as service  # noqa: F401  (the pytest fixture)
from test_governance_egress import SCOPE_ID
from test_records_read_routes_agree import (
    a_delegated_session,
    a_rule_that_withholds_one_row,
    another_thread,
    change_before_disclosure,
    compare_routes,
    disclosure_outcomes,
    normalised,
    read_on,
    reply_or_refusal,
)
from test_records_reads_last_commit import (
    QUERY,
    a_release_policy_past_its_bounded_check,
    read_as,
    store_thread_held,
)

from evermatter import access
from evermatter.governance import policy

MARKER = ".policy-mutation.pending.json"


def the_policy_past_the_bounded_check(root):
    """A release rule that withholds one row from the guest, in a governance folder past the check's entry cap."""
    a_rule_that_withholds_one_row(root)
    a_release_policy_past_its_bounded_check(root)
    assert policy.disclosure_authority_stamp(root, OWNER) is None, "the bounded check proved the policy's stamp"


def an_access_file_past_its_size_cap(root, excluded="Private/Secret.md"):
    """An `_access.yaml` that excludes ``excluded`` and is larger than the bounded Access check reads."""
    padding = "# " + "x" * 98 + "\n"
    text = f"excluded: ['{excluded}']\n" + padding * (access.PUBLICATION_POLICY_MAX_BYTES // len(padding) + 1)
    access.access_config_path(root).write_text(text, encoding="utf-8")
    assert access.bounded_policy_state(root) is None, "the bounded check proved the Access rules"


def both_routes(root, server, monkeypatch, read):
    """One read on the queue route, then on the snapshot route with the store thread held: a read that queued would
    wait for the thread, answer late and name the queue route. Both replies, the snapshot's route, exits and inside
    labels, and the disclosures of each."""
    start, _ = disclosure_outcomes(root, 0)
    queued, queue_route, _, _ = read_on(server, monkeypatch, "queue", read)
    after_queue, queue_disclosures = disclosure_outcomes(root, start)
    with store_thread_held(server) as (_holder, release):
        late = threading.Timer(10, release.set)
        late.start()
        try:
            beside, route, exits, inside = read_on(server, monkeypatch, "snapshot", read)
        finally:
            late.cancel()
    _, snapshot_disclosures = disclosure_outcomes(root, after_queue)
    assert queue_route == "queue"
    return queued, beside, (route, exits, inside), (queue_disclosures, snapshot_disclosures)


@pytest.mark.parametrize("guest, titles", [(False, ["Canonical", "Private row"]), (True, ["Canonical"])],
                         ids=["owner", "guest"])
def test_a_read_under_a_release_policy_past_the_bounded_check_answers_on_its_snapshot(
        service, monkeypatch, guest, titles):
    """Defect: a read whose release policy passed the bounded check's entry cap queued for the store thread, so a long
    maintenance unit held it. It decides under the whole policy on its own snapshot and answers each caller the
    queue's rows and disclosures while the store thread is held."""
    root, server = service.root, runtime._server(service.root)
    the_policy_past_the_bounded_check(root)
    who = GUEST if guest else OWNER
    queued, beside, route, disclosures = both_routes(root, server, monkeypatch, lambda: read_as(root, who, QUERY))

    assert sorted(row["title"] for row in queued["rows"]) == titles
    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert route == ("snapshot", [], ["restricted_release"])


def test_a_read_under_an_access_file_past_the_bounded_check_answers_on_its_snapshot(service, monkeypatch):
    """Defect: a read whose `_access.yaml` passed the bounded check's size cap queued for the store thread. It reads
    the whole file on its own snapshot: the file's exclusion withholds a collection from the owner's inventory as on
    the queue, and a guest's query of the store collection answers the queue's rows."""
    from test_collection_store_service import A_PATH, CID

    from evermatter.kbdir import managed_split

    root, server = service.root, runtime._server(service.root)
    call(root, "record_memory", action="append", collection=KEY, item={"title": "Filed row"}, why="a visible row")
    an_access_file_past_its_size_cap(root, managed_split(A_PATH))
    inventory = {"action": "inspect"}
    for who, arguments, inside in ((OWNER, inventory, []), (GUEST, QUERY, ["restricted_release"])):
        queued, beside, route, disclosures = both_routes(
            root, server, monkeypatch, lambda who=who, arguments=arguments: read_as(root, who, arguments))
        assert normalised(beside) == normalised(queued)
        assert disclosures[1] == disclosures[0]
        assert route == ("snapshot", [], inside)
        if arguments is inventory:
            assert [row["collection_id"] for row in queued["collections"]] == [CID], "the exclusion withholds KEY"
        else:
            assert [row["title"] for row in queued["rows"]] == ["Canonical"]


def unavailable_custody(root, monkeypatch, tmp_path):
    from evermatter.governance import authorization_custody

    monkeypatch.setenv(authorization_custody.CONTROL_FILE_ENV, str(tmp_path / "missing-control.json"))


def an_orphan_marker(root, monkeypatch, tmp_path):
    (policy.governance_root(root) / MARKER).write_text("{}", encoding="utf-8")


def a_pending_policy_mutation(root, monkeypatch, tmp_path):
    """The vault's first governed policy commit, stopped after it wrote its document: its journal stays pending."""
    from test_governance_policy import _pending_first_policy_commit

    from evermatter import reserved_paths

    with reserved_paths._owner_authority_scope("govern_memory"):
        _pending_first_policy_commit(root)
    assert (policy.governance_root(root) / MARKER).exists()


@pytest.mark.parametrize("state", [unavailable_custody, an_orphan_marker, a_pending_policy_mutation],
                         ids=lambda state: state.__name__.replace("_", " "))
def test_a_read_in_a_guarded_policy_state_answers_what_the_queue_answers(service, monkeypatch, tmp_path, state):
    """Unavailable custody, an orphan marker and a pending mutation leave the policy unproven to the bounded check.
    The read decides under what `policy.load` gives the store thread, the fail-closed floor or the last good policy,
    and its owner's and guest's queries answer what the queue answers without queueing."""
    root, server = service.root, runtime._server(service.root)
    a_rule_that_withholds_one_row(root)
    state(root, monkeypatch, tmp_path)
    for who in (OWNER, GUEST):
        queued, beside, route, disclosures = both_routes(
            root, server, monkeypatch, reply_or_refusal(lambda who=who: read_as(root, who, QUERY)))
        assert normalised(beside) == normalised(queued)
        assert disclosures[1] == disclosures[0]
        # A refusal never marks the snapshot read served, so only the exits and inside labels name its route.
        assert route[1:] == ([], ["restricted_release"]), route


def test_a_delegated_session_in_a_blocked_enrolled_vault_answers_what_the_queue_answers(service, monkeypatch, tmp_path):
    """Defect: in an enrolled vault whose custody control names another activation than the store pointer, the policy
    stamp holds no session part, while the session's decisions record one. Every release failed its recheck, so the
    read refused `QUERY_RELEASE_CHANGED` where the queue answers. It queues (`release_policy_unproven`) until task 4.7.
    """
    from dataclasses import replace

    from evermatter.governance import authorization_custody

    root, server = service.root, runtime._server(service.root)
    who = a_delegated_session(service, monkeypatch, tmp_path)
    custody = authorization_custody.load_authorization_custody(root, now=0)
    another_activation = replace(custody.control, activation_epoch=custody.control.activation_epoch + 1)
    monkeypatch.setattr(authorization_custody, "_load_authorization_custody_once",
                        lambda *_, **__: replace(custody, control=another_activation))
    assert policy.disclosure_authority_stamp(root, who) is None, "the control names the pointer's activation"
    queued, beside, route, disclosures = compare_routes(
        root, server, monkeypatch, reply_or_refusal(lambda: read_as(root, who, QUERY)))

    assert queued.get("refused") == "COLLECTION_NOT_FOUND", queued
    assert normalised(beside) == normalised(queued)
    assert disclosures[1] == disclosures[0]
    assert route == ("queue", ["release_policy_unproven"], ["restricted_release"])


def test_a_read_under_an_unreadable_access_file_answers_what_the_queue_answers(service, monkeypatch):
    """An `_access.yaml` that cannot be read gives the degraded Access state on both routes, and the read answers on
    its own snapshot."""
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("a file mode that denies reading needs a POSIX user other than root")
    root, server = service.root, runtime._server(service.root)
    a_rule_that_withholds_one_row(root)
    path = access.access_config_path(root)
    path.write_text("excluded: ['Private/Secret.md']\n", encoding="utf-8")
    path.chmod(0)
    try:
        assert access.bounded_policy_state(root) is None
        for who, arguments in ((OWNER, {"action": "inspect"}), (GUEST, QUERY)):
            queued, beside, route, disclosures = both_routes(
                root, server, monkeypatch,
                reply_or_refusal(lambda who=who, arguments=arguments: read_as(root, who, arguments)))
            assert normalised(beside) == normalised(queued)
            assert disclosures[1] == disclosures[0]
            assert route[1] == [], route
    finally:
        path.chmod(0o644)


def marker_written(root):
    (policy.governance_root(root) / MARKER).write_text("{}", encoding="utf-8")


def a_marker_appears(root):
    return lambda: marker_written(root)


def the_marker_changes(root):
    marker_written(root)
    return lambda: (policy.governance_root(root) / MARKER).write_text('{"changed": true}', encoding="utf-8")


def a_governed_commit_completes(root):
    """A governed policy commit, proposed before the read and committed by another session after its first phase."""
    from test_governance_policy import _propose

    from evermatter import reserved_paths
    from evermatter.governance.principal import owner_principal
    from evermatter.governance.tool import op_govern_memory

    with reserved_paths._owner_authority_scope("govern_memory"):
        proposal = _propose(root)

    def commit():
        with reserved_paths._owner_authority_scope("govern_memory"):
            op_govern_memory(root, operation="commit", principal=owner_principal(),
                             proposal_id=proposal["proposal_id"])

    return lambda: another_thread(commit)


def a_rule_replaced_by_rename(root):
    def replace():
        rules = policy.governance_root(root) / "rules"
        staged = rules / ".patterns-external.yaml.tmp"
        staged.write_text((rules / "patterns-external.yaml").read_text(encoding="utf-8").replace(
            "ceiling: 0", "ceiling: 6"), encoding="utf-8")
        os.replace(staged, rules / "patterns-external.yaml")

    return replace


def a_grant_deleted(root):
    """A standing grant that releases the withheld row to the guest, deleted after the read decided under it."""
    from evermatter.governance import egress

    grant = policy.governance_root(root) / "grants" / "guest.yaml"
    grant.parent.mkdir(exist_ok=True)
    grant.write_text(f'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nkind: standing\nscope_ids: ["{SCOPE_ID}"]\n'
                     f"audience: {GUEST.audience_id}\nceiling: {egress.LEVEL_FULL}\n", encoding="utf-8")
    return grant.unlink


def an_access_edit(root):
    def edit():
        path = access.access_config_path(root)
        path.write_text(path.read_text(encoding="utf-8").replace("Private/Secret.md", "Private/Other.md"),
                        encoding="utf-8")

    return edit


def a_registry_written_by_another_session(root, path_of, save):
    """The registry file that ``save`` writes, put in place after the read decided. A save ends by replacing the file,
    and the release reads only the file. The save itself runs before the read, whose deadline it would outlast, and
    its file is set aside until the change."""
    save()
    path = Path(path_of(root))
    saved = path.read_bytes()
    path.unlink()

    def write():
        staged = path.with_name(f".{path.name}.tmp")
        staged.write_bytes(saved)
        os.replace(staged, path)

    return write


def a_new_note_type_area(root):
    from test_promoted_note_types import MEETING_TYPE
    from test_promoted_note_types import _save as save_note_types

    from evermatter import note_types

    return a_registry_written_by_another_session(root, note_types.overlay_path, lambda: save_note_types(
        root, {"upsert": {"meeting-note": MEETING_TYPE}}, "meetings get a folder"))


def a_new_home(root):
    from test_vault_homes import EQUIPMENT
    from test_vault_homes import _save as save_homes

    from evermatter import homes

    return a_registry_written_by_another_session(root, homes.registry_path,
                                                 lambda: save_homes(root, {"equipment": EQUIPMENT}))


#: Each case starts a whole service, so no two cases catch the same failure.
CHANGES = [a_marker_appears, the_marker_changes, a_governed_commit_completes, a_rule_replaced_by_rename,
           a_grant_deleted, an_access_edit, a_new_note_type_area, a_new_home]


@pytest.mark.parametrize("change", CHANGES, ids=lambda change: change.__name__.replace("_", " "))
def test_a_change_after_the_decision_withholds_the_page_it_decided(service, monkeypatch, change):
    """The release compares, inside the receipt's transaction, what the read decided under: the pending marker, the
    policy folders, the guard, the Access file and the two files that define the areas. A change between the first
    phase and the cutoff withholds the page, and one fresh snapshot answers what the queue answers after it."""
    root, server = service.root, runtime._server(service.root)
    the_policy_past_the_bounded_check(root)
    an_access_file_past_its_size_cap(root)
    read = reply_or_refusal(lambda: read_as(root, GUEST, QUERY))
    attempts = change_before_disclosure(monkeypatch, change(root))
    reply = read()
    queued, _, _, _ = read_on(server, monkeypatch, "queue", read)

    assert len(attempts) == 2, "the first page was withheld and one fresh snapshot decided"
    assert normalised(reply) == normalised(queued)


@pytest.mark.parametrize("slip, attempts_made", [("closed: [Private]\n", 2), ("", 1)], ids=["a faulty file", "a sound file"])
def test_the_kept_access_rules_count_at_the_release_only_beside_a_fault(service, monkeypatch, slip, attempts_made):
    """Beside a fault the rules in force also come from the copy that another process keeps. The release compared the
    stat of the file alone, so a folder that the copy closed after the first phase still left in that page. A file that
    reads well decides alone, and a new copy withholds nothing there."""
    import json

    from test_collection_store_service import manifest_path

    from evermatter import state_paths
    from evermatter.kbdir import managed_split

    root, server = service.root, runtime._server(service.root)
    an_access_file_past_its_size_cap(root)
    path = access.access_config_path(root)
    path.write_text(slip + path.read_text(encoding="utf-8"), encoding="utf-8")
    copy = state_paths.vault_state_dir(root) / access.KEPT_RULES_FILENAME

    def another_process_closes_the_collection():
        staged = copy.with_name("staged")
        staged.write_text(json.dumps({"fingerprint": "other", "readonly": [], "excluded": [managed_split(manifest_path())]}),
                          encoding="utf-8")
        os.replace(staged, copy)

    read = reply_or_refusal(lambda: read_as(root, GUEST, QUERY))
    attempts = change_before_disclosure(monkeypatch, another_process_closes_the_collection)
    reply = read()
    queued, _, _, _ = read_on(server, monkeypatch, "queue", read)

    assert len(attempts) == attempts_made
    assert normalised(reply) == normalised(queued)
    assert ("Canonical" in str(reply)) is not bool(slip)


def test_a_rule_rewritten_in_place_before_the_first_phase_withholds_the_page_it_decided(service, monkeypatch):
    """The receipt's recheck stats the kind folders, not the files in them, so only the first phase's walk sees a rule
    rewritten in place (design D4). A rewrite between the decision and that walk withholds the page decided under the
    old rule, and one fresh snapshot answers what the queue answers after it: the new rule withholds the row that the
    old rule released."""
    from evermatter.collection_store import unproven_release

    root, server = service.root, runtime._server(service.root)
    the_policy_past_the_bounded_check(root)
    rule = policy.governance_root(root) / "rules" / "patterns-external.yaml"

    def ceiling(old, new):
        # The same size, so that only the file's times change.
        rule.write_text(rule.read_text(encoding="utf-8").replace(f"ceiling: {old}", f"ceiling: {new}"),
                        encoding="utf-8")

    ceiling(0, 6)
    walk, walks = unproven_release.UnprovenRelease.walk_current, []

    def rewrite_then_walk(self):
        if self.walked:  # a decision's later calls answer from its first walk
            return walk(self)
        if not walks:
            ceiling(6, 0)
        walks.append(walk(self))
        return walks[-1]

    monkeypatch.setattr(unproven_release.UnprovenRelease, "walk_current", rewrite_then_walk)
    read = reply_or_refusal(lambda: read_as(root, GUEST, QUERY))
    reply = read()
    queued, _, _, _ = read_on(server, monkeypatch, "queue", read)

    assert [row["title"] for row in reply["rows"]] == ["Canonical"]
    assert normalised(reply) == normalised(queued)
    assert walks == [False, True], "the first phase passed the page decided under the old rule"


@contextmanager
def counting_file_system_calls(caller, calls):
    """Count the stat, link-stat and directory-listing calls that ``caller``'s thread makes while the block runs."""
    counting = threading.Event()
    originals = {name: getattr(os, name) for name in ("stat", "lstat", "scandir", "listdir")}

    def counted(name):
        def wrapper(*args, **kwargs):
            if counting.is_set() and threading.get_ident() == caller:
                calls[name] += 1
            return originals[name](*args, **kwargs)

        return wrapper

    for name in originals:
        setattr(os, name, counted(name))
    try:
        yield counting
    finally:
        for name, original in originals.items():
            setattr(os, name, original)


def test_the_receipts_recheck_costs_the_same_whatever_the_size_of_the_policy(service, monkeypatch):
    """The receipt's transaction holds the vault's receipt lock, which every other release waits for. Its recheck of
    an unproven policy reads a fixed set of stats: the same file system calls at 300 and at 3,000 policy entries, and
    no read of the Access file. The walk of the policy files runs before the receipt with no release pin held, so a
    lease move never waits on the size of a policy (design D4 and D15)."""
    from evermatter.collection_store import unproven_release
    from evermatter.governance import egress

    root = service.root
    the_policy_past_the_bounded_check(root)
    an_access_file_past_its_size_cap(root)
    caller, access_path = threading.get_ident(), access.access_config_path(root)
    calls, read_files, pins_while_walking = Counter(), [], []
    emit, walk, read_bytes = egress.emit_boundary_receipt, unproven_release.UnprovenRelease.walk_current, Path.read_bytes

    with counting_file_system_calls(caller, calls) as counting:
        def emit_counting(collector, **kwargs):
            admit = kwargs.get("admit")
            if admit is not None:
                @contextmanager
                def counted_admit():
                    counting.set()
                    try:
                        with admit() as admitted:
                            yield admitted
                    finally:
                        counting.clear()

                kwargs["admit"] = counted_admit
            return emit(collector, **kwargs)

        def walk_watched(self):
            if not self.walked:
                pins_while_walking.append(service.manager._store_release_pins)
            try:
                return walk(self)
            finally:
                pins_while_walking.append(service.manager._store_release_pins)

        def read_watched(path):
            if counting.is_set() and threading.get_ident() == caller:
                read_files.append(path)
            return read_bytes(path)

        monkeypatch.setattr(egress, "emit_boundary_receipt", emit_counting)
        monkeypatch.setattr(unproven_release.UnprovenRelease, "walk_current", walk_watched)
        monkeypatch.setattr(Path, "read_bytes", read_watched)
        # A first read can open a store reader that later reads take from the pool. That one opening is no cost of
        # the policy, so it is not counted.
        read_as(root, GUEST, QUERY)
        counted = []
        for entries in (300, 3_000):
            plans = policy.governance_root(root) / "structured-files"
            for number in range(len(list(plans.iterdir())), entries):
                (plans / f"plan-{number}.json").write_text("{}", encoding="utf-8")
            calls.clear()
            assert [row["title"] for row in read_as(root, GUEST, QUERY)["rows"]] == ["Canonical"]
            counted.append(dict(calls))

    assert counted[0] and counted[0] == counted[1], counted
    assert access_path not in read_files
    assert pins_while_walking and not any(pins_while_walking), pins_while_walking


def test_a_read_whose_deadline_cannot_fit_the_policy_walk_answers_query_timeout_at_its_deadline(
        service, monkeypatch, _query_deadline_off_the_runner_clock):
    """The walk of the policy files before the receipt checks the read's deadline at each entry. A policy whose second
    walk does not fit what remains of the deadline answers `QUERY_TIMEOUT` at the deadline, not after the walk (design D8)."""
    from evermatter.cli_ops import OpError
    from evermatter.collection_store import unproven_release
    from evermatter.query_engine import runtime as query_runtime

    root = service.root
    the_policy_past_the_bounded_check(root)
    # The test suite extends every query profile. Exercise the service's own Records deadline here.
    monkeypatch.setitem(query_runtime.PROFILES, "records", _query_deadline_off_the_runner_clock["records"])
    caller, walking, visited = threading.get_ident(), threading.Event(), []
    walk, is_file = unproven_release.UnprovenRelease.walk_current, Path.is_file

    def walk_slowly(self):
        walking.set()
        try:
            return walk(self)
        finally:
            walking.clear()

    def a_slow_entry(path, **options):
        if walking.is_set() and threading.get_ident() == caller:
            visited.append(path)
            time.sleep(0.05)  # 300 entries take 15 s, far past the Records deadline
        return is_file(path, **options)

    monkeypatch.setattr(unproven_release.UnprovenRelease, "walk_current", walk_slowly)
    monkeypatch.setattr(Path, "is_file", a_slow_entry)
    started = time.monotonic()
    with pytest.raises(OpError) as refused:
        read_as(root, GUEST, QUERY)
    ended = time.monotonic() - started

    assert refused.value.code == "QUERY_TIMEOUT", refused.value
    assert visited, "the read reached its walk"
    assert ended < 2 * query_runtime.WALL_BACKSTOP_MS / 1000, "the read walked past its own deadline"


def test_the_first_restricted_read_is_not_withheld_when_its_receipt_creates_the_governance_sidecar(
        service, monkeypatch):
    """A vault's first receipt creates the governance sidecar and an events folder under `_Governance`. A release that
    compared the guard's whole observation or the governance folder's times would withhold that first read every
    time, and its fresh snapshot would refuse `QUERY_RELEASE_CHANGED`. It compares the guard state and the folder's
    identity, so the first read releases its page."""
    from evermatter.governance import store as governance_store

    root = service.root
    the_policy_past_the_bounded_check(root)
    assert not governance_store.sidecar_path(root).exists(), "an earlier step created the sidecar"
    attempts = change_before_disclosure(monkeypatch, lambda: None)

    assert [row["title"] for row in read_as(root, GUEST, QUERY)["rows"]] == ["Canonical"]
    assert len(attempts) == 1, "the first page was withheld"
    assert governance_store.sidecar_path(root).exists()

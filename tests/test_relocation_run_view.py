"""Who may act on a relocation run, and what the run seals and returns (D9 of relocate-pages-in-one-curation-call).

A run is sealed under its proposer's view as one key: the audience, the purpose, the connector
ceiling, the registry assignment and the session's grants. Only a caller under that key applies or
resumes the run; a caller that sees the whole vault may also read it and propose its undo. No plan,
receipt or reply of a run carries the text of a page. Pages are invented; each test names the
failure it catches.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from granted_writer import ISSUER, grant_writer
from test_curation_relocate import (
    INSIGHTS,
    RESEARCH,
    _link,
    _observed_note,
    _write,
    propose_relocation,
)
from test_relocation_links_move import (
    _approve,
    _Barriers,
    _broken,
    _landed,
    _ProcessCut,
    _undo_plans,
)

from evermatter import curation, relocate
from evermatter.governance import egress
from evermatter.governance.principal import (
    RequestPrincipal,
    effective_principal,
    owner_principal,
    request_scope,
)

INBOX = f"{RESEARCH}/Harbor/Inbox"
WITHHELD_SCOPE = "01ARZ3NDEKTSV4RRFFQ69G5GW8"
#: A phrase that only the withheld insight holds, beside its link to the moved note.
MARKER = "Rip-current warning for the north jetty"


def _harbor(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Callable[[str], RequestPrincipal], dict[str, str]]:
    """An inbox note that a withheld insight and a note the client sees both link, and a client
    factory whose connector withholds that insight."""
    page = _write(vault, f"{INBOX}/harbor-plan.md", _observed_note("Harbor Plan", "The plan."))
    hidden = _write(
        vault,
        f"{INSIGHTS}/Tide chart.md",
        f"---\nexomem_id: {uuid.uuid4()}\ntype: insight\nstatus: active\ncreated: 2026-04-03\n"
        f"sources: []\n---\n\n# Tide chart\n\n{MARKER}: {_link(page)}\n",
    )
    seen = _write(
        vault,
        f"{RESEARCH}/Harbor/seen-linker.md",
        _observed_note("Seen linker", f"See {_link(page)}."),
    )
    _write(
        vault,
        "Knowledge Base/_Governance/scopes/withheld.yaml",
        f"governance_version: 1\nid: {WITHHELD_SCOPE}\nname: Withheld\n"
        'paths: ["Notes/Insights/Tide chart.md"]\n',
    )
    writer = grant_writer(
        vault,
        tmp_path,
        monkeypatch,
        writable_paths=["Notes/Research/Harbor/**"],
        capture_paths=[INBOX],
        protected=[WITHHELD_SCOPE],
    )
    return writer, {"page": page, "hidden": hidden, "seen": seen}


def _refused(call: Callable[[], object]) -> curation.CurationError:
    with pytest.raises(curation.CurationError) as refused:
        call()
    return refused.value


def _shown(*answers: object) -> str:
    return json.dumps(
        [
            [answer.code, answer.reason] if isinstance(answer, curation.CurationError) else answer
            for answer in answers
        ],
        default=str,
    )


def _to_the_end(
    vault: Path, proposed: dict[str, object], first: dict[str, object]
) -> dict[str, object]:
    result = first
    while result["phase"] == "executing":
        result = curation.resume(vault, run_id=proposed["run_id"], plan_id=proposed["plan_id"])
    return result


def _undo(vault: Path, run_id: str) -> dict[str, object]:
    undo = curation.propose_compensation(vault, run_id=run_id)
    assert undo.get("plan_id"), undo
    return undo


def _apply_undo(vault: Path, run_id: str, undo: dict[str, object]) -> dict[str, object]:
    undone = curation.apply_compensation(
        vault,
        run_id=run_id,
        plan_id=str(undo["plan_id"]),
        expected_plan_fingerprint=str(undo["plan_fingerprint"]),
        why="Undo the relocation.",
    )
    while undone["phase"] == "executing":
        undone = curation.resume(vault, run_id=run_id, plan_id=str(undo["plan_id"]))
    return undone


def test_an_owner_run_is_closed_to_a_client_whose_connector_withholds_a_page_it_rewrote(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner relocates a note that a withheld insight links, beside a phrase only that insight
    holds, and the run completes. A client whose connector withholds the insight then asks for the
    run's status, its preview and its undo.

    It catches a status or an undo proposal that names or counts the withheld insight to that
    client, and an undo plan or a receipt that carries the text around a rewritten link.
    """
    writer, paths = _harbor(vault, tmp_path, monkeypatch)
    client = writer("owner")
    owner = owner_principal(surface="mcp")
    with request_scope(owner):
        proposed = propose_relocation(vault, pages=[paths["page"]])
        done = _to_the_end(vault, proposed, _approve(vault, proposed))
    assert done["phase"] == "completed", done
    landing = _landed(vault, str(proposed["run_id"]))[paths["page"]]
    assert f"{MARKER}: {_link(landing)}" in (vault / paths["hidden"]).read_text(encoding="utf-8")
    run_id = str(proposed["run_id"])

    with request_scope(client):
        refusals = [
            _refused(lambda: curation.status(vault, run_id=run_id)),
            _refused(lambda: curation.preview(vault, run_id=run_id)),
            _refused(lambda: curation.propose_compensation(vault, run_id=run_id)),
        ]

    for refusal in refusals:
        assert refusal.code == "CURATION_RUN_OTHER_VIEW", refusal
        assert refusal.reason.startswith(
            "this run was proposed under another view than this connection's"
        )
    shown = _shown(*refusals)
    assert "Tide chart" not in shown and MARKER not in shown, shown
    # The run's proposer is named only to a caller that sees the whole vault.
    assert "owner" not in shown and "surface" not in shown, shown

    with request_scope(owner):
        status = curation.status(vault, run_id=run_id)
        undo = _undo(vault, run_id)
    receipts = curation.CurationStore(vault).reconstruct(run_id)["receipts"]
    for carried in (status, undo, receipts, *_undo_plans(vault, run_id)):
        assert MARKER not in _shown(carried), carried
    with request_scope(owner):
        undone = _apply_undo(vault, run_id, undo)
    assert undone["phase"] == "compensated", undone
    assert f"{MARKER}: {_link(paths['page'])}" in (vault / paths["hidden"]).read_text(
        encoding="utf-8"
    )


def test_a_client_run_is_open_to_a_caller_that_sees_the_whole_vault_who_undoes_it_under_its_own_view(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client whose connector withholds an insight relocates a note and the run completes. The
    owner then reads the run, tries to resume it, and proposes and applies its undo; the client
    tries to apply the owner's undo and reads the run.

    It catches an owner refused a run it may read, a run resumed under a view other than the one
    it was approved under, a refusal that does not say where the run can go on, and an undo
    applied under a view other than the one that proposed it, and a client told to propose
    again a run whose undo the owner holds.
    """
    writer, paths = _harbor(vault, tmp_path, monkeypatch)
    client = writer("owner")
    owner = owner_principal(surface="mcp")
    with request_scope(client):
        proposed = propose_relocation(vault, pages=[paths["page"]])
        done = _to_the_end(vault, proposed, _approve(vault, proposed))
    assert done["phase"] == "completed", done
    run_id = str(proposed["run_id"])

    with request_scope(owner):
        status = curation.status(vault, run_id=run_id)
        preview = curation.preview(vault, run_id=run_id)
        held = _refused(
            lambda: curation.resume(vault, run_id=run_id, plan_id=str(proposed["plan_id"]))
        )
        undo = _undo(vault, run_id)
    assert status["phase"] == "completed", status
    assert preview["run_id"] == run_id
    assert held.code == "CURATION_RUN_OTHER_VIEW", held
    assert "the connector 'writer' for the audience 'owner'" in held.reason, held.reason

    with request_scope(client):
        other = _refused(
            lambda: curation.apply_compensation(
                vault,
                run_id=run_id,
                plan_id=str(undo["plan_id"]),
                expected_plan_fingerprint=str(undo["plan_fingerprint"]),
                why="Undo the relocation.",
            )
        )
    assert other.code == "CURATION_RUN_OTHER_VIEW", other
    assert "writer" not in other.reason
    with request_scope(client):
        watched = _refused(lambda: curation.status(vault, run_id=run_id))
    assert watched.code == "CURATION_RUN_OTHER_VIEW", watched
    assert "is being undone under another view" in watched.reason, watched.reason
    assert "propose the relocation again" not in watched.reason

    with request_scope(owner):
        undone = _apply_undo(vault, run_id, undo)
    assert undone["phase"] == "compensated", undone
    assert (vault / paths["page"]).exists()
    assert _broken(vault, [paths["page"]]) == set()


def test_two_clients_under_one_connector_but_different_audiences_cannot_act_on_each_others_run(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One connector serves two audiences. A relocation proposed under one audience is applied,
    then read, by a caller under the other.

    It catches a run keyed by the connector's ceiling alone, which lets a caller apply a run
    whose pages were judged for another audience.
    """
    writer, paths = _harbor(vault, tmp_path, monkeypatch)
    first, second = writer("owner"), writer("external")
    with request_scope(first):
        proposed = propose_relocation(vault, pages=[paths["page"]])
    run_id = str(proposed["run_id"])

    with request_scope(second):
        refusals = [
            _refused(lambda: _approve(vault, proposed)),
            _refused(lambda: curation.status(vault, run_id=run_id)),
        ]

    assert [refusal.code for refusal in refusals] == ["CURATION_RUN_OTHER_VIEW"] * 2
    assert all("writer" not in refusal.reason for refusal in refusals)
    assert (vault / paths["page"]).exists()
    assert curation.CurationStore(vault).reconstruct(run_id)["receipts"] == []
    with request_scope(first):
        assert _to_the_end(vault, proposed, _approve(vault, proposed))["phase"] == "completed"


def test_an_owner_caller_without_raw_authority_cannot_act_on_a_run_proposed_with_it(
    vault: Path,
) -> None:
    """The owner proposes a relocation through a surface with RAW authority; an owner caller on a
    surface without it then applies, and reads, the run.

    It catches a run key that leaves out whether anything is withheld from the caller, which lets
    an owner caller whose view hides pages read a run judged under the whole view.
    """
    page = _write(vault, f"{INBOX}/harbor-plan.md", _observed_note("Harbor Plan", "The plan."))
    paths = {"page": page}
    full, narrower = owner_principal(surface="mcp"), owner_principal(surface="review-confirmation")
    with request_scope(full):
        assert egress.caller_restricted(vault) is False
        proposed = propose_relocation(vault, pages=[paths["page"]])
    run_id = str(proposed["run_id"])

    with request_scope(narrower):
        assert egress.caller_restricted(vault) is True
        refusals = [
            _refused(lambda: _approve(vault, proposed)),
            _refused(lambda: curation.status(vault, run_id=run_id)),
        ]

    assert [refusal.code for refusal in refusals] == ["CURATION_RUN_OTHER_VIEW"] * 2
    assert (vault / paths["page"]).exists()
    assert curation.CurationStore(vault).reconstruct(run_id)["receipts"] == []


def _session_grants(monkeypatch: pytest.MonkeyPatch, grants: dict[str, str | None]) -> None:
    """Each session id's grants digest, None when its grants cannot be read; any other caller as
    the vault answers it."""
    real = egress.session_view

    def view(root: Path) -> tuple[str | None, str] | None:
        who = effective_principal()
        if who.authorization_session_id in grants:
            digest = grants[who.authorization_session_id]
            return None if digest is None else (who.purpose, digest)
        return real(root)

    monkeypatch.setattr(egress, "session_view", view)


def test_a_run_goes_on_in_a_new_session_with_equal_grants_and_only_there(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client relocates two notes in one session and the call stops after the first move. It
    resumes in a new session whose grants are equal, after one whose grants differ, one whose
    grants cannot be read, and an edit of the connector configuration that leaves its denied
    scopes as they are.

    It catches a run keyed by the session, which a new login cannot resume, a run keyed by
    nothing of the session's grants, which a session with other grants resumes, an unread grant
    set hashed into the key, and a run keyed by the configuration's revision.
    """
    writer, paths = _harbor(vault, tmp_path, monkeypatch)
    second = _write(
        vault,
        f"{INBOX}/harbor-chart.md",
        _observed_note("Harbor Chart", f"Beside {_link(paths['page'])}."),
    )
    first_session, new_session, other_session, unread_session = (
        f"authorization-session:{digit * 32}" for digit in "1234"
    )
    _session_grants(
        monkeypatch,
        {
            first_session: "a" * 64,
            new_session: "a" * 64,
            other_session: "b" * 64,
            unread_session: None,
        },
    )
    client = writer("owner")
    with request_scope(replace(client, authorization_session_id=first_session)):
        proposed = propose_relocation(vault, pages=[paths["page"], second])
        barriers = _Barriers(monkeypatch)
        barriers.cut("after-terminal-receipt")
        with pytest.raises(_ProcessCut):
            _approve(vault, proposed)
        barriers.clear()
    run_id, plan_id = str(proposed["run_id"]), str(proposed["plan_id"])

    with request_scope(replace(client, authorization_session_id=other_session)):
        other = _refused(lambda: curation.resume(vault, run_id=run_id, plan_id=plan_id))
    with request_scope(replace(client, authorization_session_id=unread_session)):
        unread = _refused(lambda: curation.resume(vault, run_id=run_id, plan_id=plan_id))
    assert other.code == "CURATION_RUN_OTHER_VIEW", other
    assert unread.code == "CURATION_VIEW_UNAVAILABLE", unread
    assert "cannot be read now" in unread.reason

    # The host adds a second client; the writer's own entry and the denied scopes stay as they are.
    config = tmp_path / "host-boundary.json"
    edited = json.loads(config.read_text(encoding="utf-8"))
    edited["clients"].append(
        {
            "issuer": ISSUER,
            "client_id": "reader",
            "denied_scope_ids": edited["default_denied_scope_ids"],
        }
    )
    config.write_text(json.dumps(edited), encoding="utf-8")
    with request_scope(replace(client, authorization_session_id=new_session)):
        result = _to_the_end(
            vault, proposed, curation.resume(vault, run_id=run_id, plan_id=plan_id)
        )

    assert result["phase"] == "completed", result
    assert not (vault / paths["page"]).exists() and not (vault / second).exists()
    # Only the insight the client cannot see keeps its link to the old path (a stated residual).
    assert {page for page, _old in _broken(vault, [paths["page"], second])} == {paths["hidden"]}


def test_a_caller_whose_view_cannot_be_read_neither_seals_nor_resumes_a_run(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client proposes a relocation in a session whose grants cannot be read. Then its
    connector configuration cannot be read while it resumes a run it proposed before.

    It catches a key read as empty and shared by every caller whose view is unread, which would
    let any of them seal or resume the run.
    """
    writer, paths = _harbor(vault, tmp_path, monkeypatch)
    client = writer("owner")
    unread_session = f"authorization-session:{'5' * 32}"
    _session_grants(monkeypatch, {unread_session: None})
    other = _write(vault, f"{INBOX}/harbor-chart.md", _observed_note("Harbor Chart", "A chart."))
    with request_scope(replace(client, authorization_session_id=unread_session)):
        sealed = _refused(lambda: relocate.propose(vault, pages=[other]))
    assert sealed.code == "CURATION_VIEW_UNAVAILABLE", sealed
    assert "try again once it can be read" in sealed.reason
    config = tmp_path / "host-boundary.json"
    readable = config.read_text(encoding="utf-8")
    with request_scope(client):
        proposed = propose_relocation(vault, pages=[paths["page"]])
        barriers = _Barriers(monkeypatch)
        barriers.cut("after-prepared-state")
        with pytest.raises(_ProcessCut):
            _approve(vault, proposed)
        barriers.clear()
    run_id, plan_id = str(proposed["run_id"]), str(proposed["plan_id"])

    config.write_text("{ not json", encoding="utf-8")
    with request_scope(client):
        held = _refused(lambda: curation.resume(vault, run_id=run_id, plan_id=plan_id))

    assert held.code == "CURATION_VIEW_UNAVAILABLE", held
    assert (vault / paths["page"]).exists()
    config.write_text(readable, encoding="utf-8")
    with request_scope(client):
        result = _to_the_end(
            vault, proposed, curation.resume(vault, run_id=run_id, plan_id=plan_id)
        )
    assert result["phase"] == "completed", result


def test_a_run_sealed_without_a_key_keeps_its_earlier_rules(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plan written by hand carries no run key: a client proposes a rename in its inbox, and
    the owner reads and applies it.

    It catches a gate that refuses or crashes on a plan with no sealed key, where the earlier
    rules let any caller that may write the pages act on it.
    """
    writer, _paths = _harbor(vault, tmp_path, monkeypatch)
    client = writer("owner")
    draft = _write(vault, f"{INBOX}/harbor-draft.md", _observed_note("Harbor Draft", "A draft."))
    renamed = f"{INBOX}/harbor-draft-renamed.md"
    plan = {
        "version": 1,
        "title": "Rename by hand",
        "steps": [
            {"step_id": "move-1", "kind": "move", "args": {"old_path": draft, "new_path": renamed}}
        ],
    }
    with request_scope(client):
        sealed = curation.seal_proposal(vault, curation.prepare_proposal(vault, plan))
    stored = curation.CurationStore(vault).load_plan(str(sealed["run_id"]))
    assert "run_key" not in stored and "proposer" not in stored

    with request_scope(owner_principal(surface="mcp")):
        status = curation.status(vault, run_id=str(sealed["run_id"]))
        applied = _to_the_end(vault, sealed, _approve(vault, sealed))
    assert status["run_id"] == sealed["run_id"]
    assert applied["phase"] == "completed", applied
    assert (vault / renamed).exists() and not (vault / draft).exists()


def test_the_session_view_digests_the_grants_and_not_the_session_that_holds_them(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sessions of one audience whose grants name the same page, scope, level and purpose, under
    their own session and grant ids; one whose grant names another level; one whose grants cannot
    be read; and one whose grant index is past its bound.

    It catches a digest that changes with the login, which a new session could not resume under,
    one that ignores what a grant releases, and an unread grant set taken for an empty one.
    """
    import sqlite3
    from contextlib import contextmanager

    from evermatter.governance import (
        authorization_session_authority,
        authorization_session_lifecycle,
    )

    page = "Knowledge Base/Notes/Research/Harbor/buoy-note-01.md"

    def context(digit: str) -> authorization_session_lifecycle.AuthorizationSessionContext:
        return authorization_session_lifecycle.AuthorizationSessionContext(
            session_id=f"authorization-session:{digit * 32}",
            principal_id="external",
            issuer_family="mcp-oauth",
            cell_id="cell-1",
            logical_vault_id="logical-vault-1",
            keyring_id="keyring-1",
            credential_generation=1,
            expires_at=1_900_000_000,
        )

    def grant(
        session: str, digit: str, ceiling: str
    ) -> authorization_session_authority.SessionGrant:
        held = authorization_session_authority.SessionMembership(
            path=page, fingerprint="f" * 64, scope_ids=("S1",)
        )
        return authorization_session_authority.SessionGrant(
            grant_id=digit * 64,
            authorization_session_id=session,
            principal_id="external",
            issuer_family="mcp-oauth",
            audience="external",
            purpose="support",
            ceiling=ceiling,
            paths=(page,),
            fingerprints=("f" * 64,),
            scope_ids=("S1",),
            membership=(held,),
            policy_fingerprint="p" * 64,
            token_jti=f"token-{digit}",
            created_at=1_800_000_000,
            expires_at=1_900_000_000,
        )

    grants = {
        "1": [grant(context("1").session_id, "1", egress.LEVEL_EXCERPT)],
        "2": [grant(context("2").session_id, "2", egress.LEVEL_EXCERPT)],
        "3": [grant(context("3").session_id, "3", egress.LEVEL_FULL)],
        "6": [],
    }

    @contextmanager
    def authority(_root: Path, _basis: object):
        yield object(), effective_principal().verified_authorization_session, 1_850_000_000

    def index(_connection: object, *, context, **_fields: object):
        digit = context.session_id[-1]
        if digit == "4":
            raise sqlite3.OperationalError("the grant store is locked")
        if digit == "5":
            return None
        return authorization_session_authority.SessionGrantIndex(
            by_path={page: [(held.membership[0], held) for held in grants[digit]]}
            if grants[digit]
            else {}
        )

    monkeypatch.setattr(egress, "_read_session_grants", authority)
    monkeypatch.setattr(authorization_session_authority, "read_session_grant_index", index)

    def view(digit: str | None) -> tuple[str | None, str] | None:
        who = RequestPrincipal(audience_id="external", surface="mcp", purpose="support")
        if digit is not None:
            who = replace(
                who,
                authorization_session_id=context(digit).session_id,
                verified_authorization_session=context(digit),
            )
        with request_scope(who):
            return egress.session_view(vault)

    first, new, other, unread, unbounded, empty, none = (
        view(digit) for digit in ("1", "2", "3", "4", "5", "6", None)
    )

    assert first is not None and first[1], first
    assert new == first
    assert other is not None and other[1] != first[1]
    assert unread is None and unbounded is None
    assert empty == ("support", "") and none == ("support", "")

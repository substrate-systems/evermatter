"""A restricted writer writes only inside its writable scopes and its inbox.

A restricted writer is a non-owner under a governed vault, or the owner reached through
a connector client that denies a scope. Its client entry in the host configuration lists
the scopes it may write (`writable_scope_ids`); a configured capture path, selected by an
inbox scope, is its private inbox. Every other target answers
`WRITE_REFUSED: target is unavailable` whether the target is withheld, absent or only
read-only, and the owner's own writes stay as they were.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import uuid
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest
from test_connector_boundary import (
    INBOX,
    PRIVATE,
    PUBLIC,
    SCOPE,
    configured_boundary as configured_boundary,
)

from granted_writer import grant_writer

from evermatter import (
    access,
    artifact_lifecycle,
    cli_ops,
    commands,
    delete_file,
    find,
    lexstore,
    original_conversion,
    original_fixity,
    originals,
    pointer_write,
    recover_from_trash,
    state_migration,
    writer_lease,
)
from evermatter import schema as schema_module
from evermatter.governance import connector_boundary, egress, membership, policy, principal
from evermatter.preserve import _sidecar_paths
from evermatter.vault_store import ownership
from evermatter.vault_store import read as store_read

RESIDUAL = "01ARZ3NDEKTSV4RRFFQ69G5FAY"
OWN = "01ARZ3NDEKTSV4RRFFQ69G5FAZ"
SHARED = "01ARZ3NDEKTSV4RRFFQ69G5FB2"
OWN_PAGE = "Knowledge Base/Notes/own.md"
OWN_NOTE = "Knowledge Base/Notes/Insights/own-note.md"
SHARED_PAGE = "Knowledge Base/Notes/shared.md"
NEW_INBOX_PAGE = "Knowledge Base/Capture/new.md"
SHARED_SOURCES = "01ARZ3NDEKTSV4RRFFQ69G5FB5"
PRIVATE_SOURCES = "01ARZ3NDEKTSV4RRFFQ69G5FB6"
SOURCES_INBOX = "Knowledge Base/Sources/Inbox/writer"
NOTES_INBOX = "Knowledge Base/Notes/Inbox/writer"
INBOX_FOLDERS = (NOTES_INBOX, SOURCES_INBOX)
INBOX_GLOBS = ("Notes/Inbox/writer/**", "Sources/Inbox/writer/**")
NEW_OUTSIDE_PAGE = "Knowledge Base/Notes/created.md"
REFUSED = "WRITE_REFUSED: target is unavailable"
NON_OWNER = "principal:" + "ab" * 32
_COMMANDS = {command.name: command for command in commands.PRODUCT_COMMANDS}


@pytest.fixture
def unarmed(configured_boundary, vault):
    """The base vault plus a residual scope, an own matter, a shared matter and a sibling client.

    `writer` is fenced from the other matter and from unclassified pages, and may write its
    inbox and its own matter. `sibling` is fenced from the writer's scopes. `full` is unfenced.
    """
    config, authenticate = configured_boundary
    scopes = vault / "Knowledge Base/_Governance/scopes"
    (scopes / "public.yaml").unlink()  # the public page is unclassified here, so the residual scope holds it
    for name, document in {
        "residual.yaml": f"governance_version: 1\nid: {RESIDUAL}\nresidual: true\ndefault_deny: true\n",
        "own.yaml": f'governance_version: 1\nid: {OWN}\nprojects: [own-matter]\npaths: ["Notes/Insights/own-*"]\n',
        "shared.yaml": f"governance_version: 1\nid: {SHARED}\nprojects: [shared-project]\n",
    }.items():
        (scopes / name).write_text(document, encoding="utf-8")
    # A page with a stable identity is edited through the semantic writer, which keeps a review and a history
    # entry beside it. The matter selects the note by path, so those entries lie outside the matter's scope.
    (vault / OWN_NOTE).parent.mkdir(parents=True, exist_ok=True)
    (vault / OWN_NOTE).write_text(
        "---\ntitle: Own note\ntype: insight\nexomem_id: 5a1e0000-0000-4000-8000-0000000000a1\nstatus: active\n---\n"
        "# Own note\n\n- [decision] Keep own text bounded.\n\n## Relations\n- relates_to [[own-peer]]\n", encoding="utf-8")
    (vault / OWN_NOTE).with_name("own-peer.md").write_text(
        "---\ntype: insight\nstatus: active\n---\n# Own peer\n\n- [decision] Keep peer text short.\n", encoding="utf-8")
    for path, project, text in ((OWN_PAGE, "own-matter", "own text"), (SHARED_PAGE, "shared-project", "shared text"),
                                (PUBLIC, "public-project", "public information text"),
                                (PRIVATE, "private-project", "protected canary text")):
        (vault / path).write_text(f"---\nproject: {project}\n---\n{text}\n", encoding="utf-8")
    # One inbox per tree: a generated destination keeps its tree, so the recap and the note land
    # under Sources and Notes. The sorted-first capture path of a tree is the one the door picks.
    (scopes / "inbox.yaml").write_text(
        f"governance_version: 1\nid: {INBOX}\npaths: {json.dumps(['Capture/**', *INBOX_GLOBS])}\n", encoding="utf-8")
    data = json.loads(config.read_text())
    data["capture_paths"] = ["Knowledge Base/Capture", *INBOX_FOLDERS]
    fenced = [SCOPE, RESIDUAL]
    data["default_denied_scope_ids"] = [SCOPE, RESIDUAL, INBOX, OWN]
    data["clients"] = [
        {"issuer": data["clients"][0]["issuer"], "client_id": client, "denied_scope_ids": denied,
         "writable_scope_ids": writable}
        for client, denied, writable in (
            ("writer", fenced, [INBOX, OWN]),
            ("sibling", [*fenced, INBOX, OWN], []),
            ("full", [], []),
        )
    ]
    config.write_text(json.dumps(data))
    assert not policy.load(vault).blocked
    return config, authenticate


@pytest.fixture
def confined(unarmed, vault):
    """`unarmed`, with the connector boundary armed so the capture path is an inbox."""
    authority = state_migration.assert_offline_migration_authority(source="isolated confined writer stop window")
    state_migration.arm_connector_boundary_offline(vault, authority=authority)
    return unarmed


def _writers(authenticate):
    """Each writer kind, as the principal that a real client binding resolves to.

    `fenced-connector` is the owner signed in through a fenced connector: audience `owner`, a client
    binding, a denied set and writable scopes. `bound-non-owner` has the same binding under another audience.
    """
    writer = authenticate("writer")
    return {
        "fenced-connector": writer,
        "bound-non-owner": dataclasses.replace(writer, audience_id=NON_OWNER),
        "unbound-non-owner": principal.RequestPrincipal(audience_id=NON_OWNER, surface="mcp"),
        "unfenced-connector": authenticate("full"),
        "administration": principal.owner_principal(surface="cli"),
    }


def _call(vault: Path, who, command: str, **kwargs: Any) -> Any:
    try:
        with principal.request_scope(who):
            result = writer_lease.invoke_command(_COMMANDS[command], vault, **kwargs)
    except Exception as error:  # noqa: BLE001 - the refusal text is the answer under test
        return {"__error__": type(error).__name__, "message": str(error)}
    return json.loads(json.dumps(result, sort_keys=True, default=str).replace(str(vault), "<vault>"))


def _refused(answer: Any) -> bool:
    return isinstance(answer, dict) and REFUSED in str(answer.get("message", ""))


def _edit(path: str) -> tuple[str, dict[str, Any]]:
    return "edit_memory", {"path": path, "why": "correct", "operation": {
        "kind": "replace_string", "old_string": "text", "new_string": "edited text"}}


def _create(path: str) -> tuple[str, dict[str, Any]]:
    return "manage_memory_file", {"operation": "create", "path": path, "content": "# New\n\nNew text.\n"}


# (target label, door request, whether each writer kind may write it)
_MATRIX = {
    "own matter page": (OWN_PAGE, _edit, dict(fenced=True, bound=True, unbound=False, unfenced=True, admin=True)),
    "own matter note with an identity": (OWN_NOTE, _edit, dict(fenced=True, bound=True, unbound=False, unfenced=True, admin=True)),
    "new inbox page": (NEW_INBOX_PAGE, _create, dict(fenced=True, bound=True, unbound=False, unfenced=True, admin=True)),
    "shared page it reads": (SHARED_PAGE, _edit, dict(fenced=False, bound=False, unbound=False, unfenced=True, admin=True)),
    "other matter page": (PRIVATE, _edit, dict(fenced=False, bound=False, unbound=False, unfenced=True, admin=True)),
    "unclassified page": (PUBLIC, _edit, dict(fenced=False, bound=False, unbound=False, unfenced=True, admin=True)),
    "new page outside the inbox": (NEW_OUTSIDE_PAGE, _create, dict(fenced=False, bound=False, unbound=False, unfenced=True, admin=True)),
}
_KINDS = {
    "fenced-connector": "fenced", "bound-non-owner": "bound", "unbound-non-owner": "unbound",
    "unfenced-connector": "unfenced", "administration": "admin",
}


@pytest.mark.parametrize("target", sorted(_MATRIX))
@pytest.mark.parametrize("kind", sorted(_KINDS))
def test_a_writer_writes_only_the_targets_its_kind_may(confined, vault, kind, target):
    """The write is admitted exactly where the table says, and a refusal changes no byte."""
    _, authenticate = confined
    path, door, expected = _MATRIX[target]
    command, arguments = door(path)
    before = (vault / path).read_bytes() if (vault / path).exists() else None

    answer = _call(vault, _writers(authenticate)[kind], command, **arguments)

    after = (vault / path).read_bytes() if (vault / path).exists() else None
    if expected[_KINDS[kind]]:
        assert not _refused(answer), answer
        assert after is not None and after != before, answer
    else:
        assert _refused(answer), answer
        assert after == before


def test_a_refused_target_answers_that_nothing_was_saved_and_what_to_do_next(confined, vault):
    """Defect: a refused target answered with no remediation and no commit state, so an agent could not tell
    whether its edit had landed or what to try next."""
    _, authenticate = confined
    writer = _writers(authenticate)["fenced-connector"]
    blocks = []
    for path, door in ((SHARED_PAGE, _edit), (PRIVATE, _edit), (NEW_OUTSIDE_PAGE, _create)):
        command, arguments = door(path)
        with principal.request_scope(writer), pytest.raises(ValueError) as refused:
            writer_lease.invoke_command(_COMMANDS[command], vault, **arguments)
        blocks.append(cli_ops.error_dict(refused.value))

    assert [block["code"] for block in blocks] == ["WRITE_REFUSED"] * 3
    assert all(block["committed"] is False and block["remediation"] for block in blocks), blocks


@pytest.mark.parametrize("path", [OWN_NOTE, NEW_INBOX_PAGE])
def test_a_fenced_writer_edits_and_appends_to_its_path_selected_page(confined, vault, path):
    """An auxiliary outside the page's path scope must not make its residual membership deny the edit."""
    _, authenticate = confined
    writer = authenticate("writer")
    if path == NEW_INBOX_PAGE:
        created = _call(vault, writer, *_create(path)[:1], **_create(path)[1])
        assert not _refused(created), created
    edited = _call(vault, writer, "edit_memory", path=path, why="Clarify the note.", operation={
        "kind": "replace_string", "old_string": "text" if path == OWN_NOTE else "New text.",
        "new_string": "Changed text.",
    })
    appended = _call(vault, writer, "manage_memory_file", operation="append", path=path, content="More text.")

    assert not _refused(edited), edited
    assert not _refused(appended), appended
    assert "Changed text." in (vault / path).read_text()
    assert "More text." in (vault / path).read_text()


def test_a_confined_writer_reads_a_hidden_link_as_withheld_and_cannot_write_over_it(confined, vault):
    """The writer's own page links a page it cannot read. Writing its gated read back would put the marker over
    the owner's link, so that write is refused with what to do instead; an edit of other text keeps the link."""
    _, authenticate = confined
    writer = authenticate("writer")
    (vault / OWN_PAGE).write_text("---\nproject: own-matter\n---\nown text, see [[private]].\n", encoding="utf-8")

    read = _call(vault, writer, "read_memory", path=OWN_PAGE, include_raw=True)
    written_back = _call(vault, writer, "manage_memory_file", operation="create", path=OWN_PAGE, overwrite=True,
                         content=f"---\nproject: own-matter\n---\n{read['body']}")
    edited = _call(vault, writer, *_edit(OWN_PAGE)[:1], **_edit(OWN_PAGE)[1])

    assert read["body"] == f"own text, see {egress.UNAVAILABLE_REFERENCE}.\n"
    assert "private" not in json.dumps(read)
    assert written_back["message"].startswith("WRITE_REFUSED: this text puts"), written_back
    assert "__error__" not in edited, edited
    assert "own edited text, see [[private]]." in (vault / OWN_PAGE).read_text()


def test_a_confined_writer_cannot_drop_one_of_two_references_to_a_hidden_page(confined, vault):
    """The path that goes is also part of the link that stays, so a search for its text would find it."""
    _, authenticate = confined
    stored = f"---\nproject: own-matter\n---\nsee {PRIVATE} and [[{PRIVATE}]]\n"
    (vault / OWN_PAGE).write_text(stored, encoding="utf-8")

    refused = _call(vault, authenticate("writer"), "manage_memory_file", operation="create", path=OWN_PAGE,
                    overwrite=True, content=stored.replace(f"see {PRIVATE}", f"see {egress.UNAVAILABLE_REFERENCE}"))

    assert refused["message"].startswith("WRITE_REFUSED: this text puts"), refused
    assert (vault / OWN_PAGE).read_text() == stored


def test_a_confined_writer_cannot_write_over_a_hidden_link_that_yaml_spells_differently(confined, vault):
    """YAML may fold or escape a link, so the page's raw text need not hold what the read gates in the parsed value."""
    _, authenticate = confined
    writer = authenticate("writer")
    stored = '---\nproject: own-matter\nsummary: "see [[priv\\x61te]]"\n---\nown text\n'
    (vault / OWN_PAGE).write_text(stored, encoding="utf-8")

    def write(summary):
        return _call(vault, writer, "manage_memory_file", operation="create", path=OWN_PAGE, overwrite=True,
                     content=f"---\nproject: own-matter\nsummary: {summary}\n---\nown text\n")

    read = _call(vault, writer, "read_memory", path=OWN_PAGE, include_raw=True)
    summary = read["frontmatter"]["summary"]
    assert summary == f"see {egress.UNAVAILABLE_REFERENCE}" and "content" not in read
    refused = write(json.dumps(summary))
    assert refused["message"].startswith("WRITE_REFUSED: this text puts"), refused
    assert (vault / OWN_PAGE).read_text() == stored

    respelled = write('"see [[private]]"')
    assert "__error__" not in respelled, respelled


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_a_confined_observation_ack_and_exact_unit_read_keep_their_parent(confined, vault, detail):
    """A committed unit reference must survive terminal shaping and remain readable without revision history."""
    _, authenticate = confined
    writer = authenticate("writer")

    observed = _call(vault, writer, "observe_memory", path=OWN_NOTE, operation="add", category="finding",
                     content="Keep an independent observation.", response_detail=detail)

    assert isinstance(observed, dict) and observed.get("unit_ref"), observed
    if detail == "full":
        assert observed["diagnostics"]["operational"]["state"] == "committed", observed
    assert "Keep an independent observation." in (vault / OWN_NOTE).read_text()
    current = _call(vault, writer, "read_memory", path=OWN_NOTE, unit_ref=observed["unit_ref"])
    assert isinstance(current, dict) and current.get("status") == "found", current
    assert current["unit"]["unit_ref"] == observed["unit_ref"]
    assert current["unit"]["content"] == "Keep an independent observation."
    assert "revision_history" not in current
    removed = _call(vault, writer, "observe_memory", path=OWN_NOTE, operation="remove",
                    unit_ref=observed["unit_ref"], expected_hash=current["parent"]["content_hash"],
                    expected_fingerprint=current["unit"]["fingerprint"], response_detail=detail)
    assert isinstance(removed, dict) and "removed_unit_ref" in removed, removed
    if detail == "full":
        assert removed["diagnostics"]["operational"]["state"] == "committed", removed
    assert removed["removed_unit_ref"] == observed["unit_ref"]
    assert "Keep an independent observation." not in (vault / OWN_NOTE).read_text()


def test_a_confined_observation_retried_under_its_key_replays_with_its_unit_reference(confined, vault):
    """The replay names the unit the first commit wrote, as the parent binding of a confined reply needs."""
    _, authenticate = confined
    writer = authenticate("writer")
    request = dict(path=OWN_NOTE, operation="add", category="finding",
                   content="Keep a retried observation.", idempotency_key="retried-observation")

    first = _call(vault, writer, "observe_memory", **request)
    retry = _call(vault, writer, "observe_memory", **request)

    assert isinstance(first, dict) and first.get("unit_ref"), first
    assert retry.get("replayed") is True and retry.get("unit_ref") == first["unit_ref"], retry
    assert (vault / OWN_NOTE).read_text().count("Keep a retried observation.") == 1


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_a_confined_writer_hears_that_a_repeated_observation_changed_nothing(confined, vault, detail):
    """The release gate finds the page of the reply's unit by the reply's `after_hash`; without it the reply is lost."""
    _, authenticate = confined
    writer = authenticate("writer")
    observed = _call(vault, writer, "observe_memory", path=OWN_NOTE, operation="add", category="finding",
                     content="Keep a repeated observation.")
    held = (vault / OWN_NOTE).read_bytes()
    current = _call(vault, writer, "read_memory", path=OWN_NOTE, unit_ref=observed["unit_ref"])
    again = _call(vault, writer, "observe_memory", path=OWN_NOTE, operation="update", category="finding",
                  content="Keep a repeated observation.", unit_ref=observed["unit_ref"],
                  expected_hash=current["parent"]["content_hash"], expected_fingerprint=current["unit"]["fingerprint"],
                  response_detail=detail)
    assert isinstance(again, dict) and again.get("unit_ref") == observed["unit_ref"], again
    assert again["mutated"] is False
    assert again["user_summary"] == "The observation already says this; nothing changed.", again
    assert (vault / OWN_NOTE).read_bytes() == held


def _committed_unit_reply(path, source, reference):
    """The public committed-terminal protocol, without unrelated producer diagnostics."""
    from evermatter import vault as vault_module

    return {"ok": True, "state": "committed", "status": "committed", "terminal": True, "mutated": True,
            "path": path, "after_hash": vault_module.content_hash(source), "unit_ref": reference}


@pytest.mark.parametrize("protection", ["connector", "raw"])
def test_a_valid_unit_parent_binding_keeps_connector_and_raw_floors(confined, vault, protection):
    from evermatter import memory_refs

    _, authenticate = confined
    path = PRIVATE if protection == "connector" else f"{NOTES_INBOX}/__exomem_raw_v1__blocked.md"
    source = ("---\ntype: insight\nstatus: active\nproject: private-project\n"
              "exomem_id: 33333333-3333-4333-8333-333333333333\n---\n- [finding] Protected content. ^kept\n")
    if protection == "raw":
        source = source.replace("project: private-project\n", "")
    (vault / path).parent.mkdir(parents=True, exist_ok=True)
    (vault / path).write_text(source, encoding="utf-8", newline="\n")
    reply = _committed_unit_reply(path, source, f"{memory_refs.ref_from_markdown(source)}#kept")
    writer = dataclasses.replace(authenticate("writer"), audience_id=NON_OWNER)

    with principal.request_scope(writer):
        assert egress.postfilter("unit_mutation", reply, vault) is None


def test_a_sibling_unit_reference_cannot_inherit_a_permitted_parent_hash(confined, vault):
    _, authenticate = confined
    reply = _committed_unit_reply(OWN_NOTE, (vault / OWN_NOTE).read_bytes().decode("utf-8"),
                                  "exomem://memory/33333333-3333-4333-8333-333333333333#kept")
    (vault / PRIVATE).write_text(
        "---\nproject: private-project\nexomem_id: 33333333-3333-4333-8333-333333333333\n---\n"
        "- [finding] Protected sibling. ^kept\n", encoding="utf-8")

    with principal.request_scope(authenticate("writer")):
        assert egress.postfilter("unit_mutation", reply, vault) is None


@pytest.mark.parametrize("change", ["stale_hash", "changed_identity", "malformed_fragment"])
def test_unit_parent_binding_requires_current_hash_identity_and_fragment(confined, vault, change):
    from evermatter import semantic_index
    from evermatter import vault as vault_module

    _, authenticate = confined
    source = (vault / OWN_NOTE).read_bytes().decode("utf-8")
    reference = semantic_index.current_parent_index_state(vault, OWN_NOTE).document.units[0].unit_ref
    reply = _committed_unit_reply(OWN_NOTE, source, reference)
    with principal.request_scope(authenticate("writer")):
        current = commands.op_read_memory(vault, path=OWN_NOTE, unit_ref=reference)
        if change == "stale_hash":
            reply["after_hash"] = current["parent"]["content_hash"] = "0" * 64
        elif change == "changed_identity":
            source = source.replace("5a1e0000-0000-4000-8000-0000000000a1", "33333333-3333-4333-8333-333333333333")
            (vault / OWN_NOTE).write_text(source, encoding="utf-8", newline="")
            reply["after_hash"] = current["parent"]["content_hash"] = vault_module.content_hash(source)
        else:
            reply["unit_ref"] = current["unit_ref"] = reference.split("#", 1)[0] + "#bad_fragment!"
        assert egress.postfilter("unit_mutation", reply, vault) is None
        assert egress.postfilter("read_memory", current, vault) is None


@pytest.mark.parametrize("resolved", [True, False])
def test_a_non_owner_is_read_only_with_any_policy_and_no_host_config(vault, resolved):
    """Missing identity cannot turn a governed vault's read-only audience into an unrestricted writer."""
    scopes = vault / "Knowledge Base/_Governance/scopes"
    scopes.mkdir(parents=True, exist_ok=True)
    (scopes / "matter.yaml").write_text(
        f'governance_version: 1\nid: {OWN}\npaths: ["Notes/**"]\n', encoding="utf-8")
    who = principal.RequestPrincipal(audience_id=NON_OWNER, surface="mcp", resolved=resolved)

    answer = _call(vault, who, *_create(NEW_OUTSIDE_PAGE)[:1], **_create(NEW_OUTSIDE_PAGE)[1])

    assert _refused(answer), answer
    assert not (vault / NEW_OUTSIDE_PAGE).exists()


@pytest.mark.parametrize("purpose_source", ["explicit", "trusted-session"])
@pytest.mark.parametrize("level", [0, 6])
def test_a_confined_write_keeps_its_explicit_or_session_purpose(confined, vault, tmp_path, monkeypatch, purpose_source, level):
    """A host write grant must not override the audience's full-read ceiling for its effective purpose."""
    import time

    from evermatter.governance import authorization_custody, authorization_session_authority, authorization_session_lifecycle
    from evermatter.governance import store as authorization_store

    _, authenticate = confined
    writer = dataclasses.replace(authenticate("writer"), audience_id=NON_OWNER)
    purpose = "limited-purpose"
    rules = vault / "Knowledge Base/_Governance/rules"
    rules.mkdir(exist_ok=True)
    (rules / "purpose.yaml").write_text(
        f"governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FC1\nscope_ids: [{INBOX}]\n"
        f"audience: {NON_OWNER}\npurpose: {purpose}\nceiling: {level}\n", encoding="utf-8")
    if purpose_source == "explicit":
        writer = writer.with_purpose(purpose)
    else:
        from test_authorization_session_wire_reconnect import _configure_v4_authority

        _configure_v4_authority(vault, tmp_path / "purpose-custody", monkeypatch)
        now = int(time.time())
        custody = authorization_custody.load_authorization_custody(vault, now=now)
        connection = authorization_store.open_authorization_session_connection(vault)
        try:
            session = authorization_session_lifecycle.open_session(
                connection, custody=custody, principal_id=NON_OWNER, issuer_family="mcp-oauth",
                now=now, ttl_seconds=600)
            authorization_session_authority.declare_purpose(
                connection, context=session.context, audience=NON_OWNER, purpose=purpose,
                now=now, expires_at=now + 300)
        finally:
            connection.close()
        writer = writer.with_verified_authorization_session(session.context, issuer_family="mcp-oauth")
        assert writer.purpose is None
    with principal.request_scope(writer):
        ceiling = connector_boundary.write_ceiling(vault, writer)
        assert ceiling is not None and ceiling.purpose == purpose
        if purpose_source == "trusted-session" and level == 6:
            # This session fixture has an older projector namespace; prove its write admission without publishing content.
            connector_boundary.require_create(vault, NEW_INBOX_PAGE)
            assert not (vault / NEW_INBOX_PAGE).exists()
            return

    answer = _call(vault, writer, *_create(NEW_INBOX_PAGE)[:1], **_create(NEW_INBOX_PAGE)[1])

    if level == 0:
        assert _refused(answer), answer
        assert not (vault / NEW_INBOX_PAGE).exists()
    else:
        assert "__error__" not in answer, answer
        assert (vault / NEW_INBOX_PAGE).is_file()


def test_an_unavailable_purpose_refuses_only_a_restricted_ceiling(confined, vault, monkeypatch):
    """A failed trusted-purpose read cannot open a restricted target or burden an unfenced owner."""
    _, authenticate = confined
    writer = dataclasses.replace(authenticate("writer"), audience_id=NON_OWNER)

    def unavailable(*args, **kwargs):
        raise egress.AuthorizationSessionDecisionUnavailable()

    monkeypatch.setattr(egress, "_declared_purpose", unavailable)
    with principal.request_scope(writer), pytest.raises(ValueError, match=REFUSED):
        connector_boundary.require_create(vault, NEW_INBOX_PAGE)
    assert connector_boundary.write_ceiling(vault, authenticate("full")) is None
    assert connector_boundary.write_ceiling(vault, principal.owner_principal(surface="library")) is None
    assert not (vault / NEW_INBOX_PAGE).exists()


def test_an_empty_policy_does_not_resolve_a_write_purpose(vault, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("an empty-policy write must not read purpose state")

    monkeypatch.setattr(egress, "_declared_purpose", unexpected)
    assert connector_boundary.write_ceiling(vault, principal.most_restrictive_principal(surface="mcp")) is None


@pytest.mark.parametrize("path", [
    "Knowledge Base/_Governance/scopes/evil.yaml",
    "Knowledge Base/.exomem-activation.json",
    "Knowledge Base/_Governance/curation/../scopes/evil.yaml",
])
def test_a_vocabulary_grant_never_authorizes_policy_or_manifest_writes(confined, vault, monkeypatch, path):
    from evermatter import activation_manifest

    _, authenticate = confined
    if path.endswith(".exomem-activation.json"):
        path = activation_manifest.manifest_path(vault).relative_to(vault).as_posix()
    # Even a registry-classified subject cannot turn a grant into policy or manifest authority.
    monkeypatch.setattr(connector_boundary, "_membership_sets", lambda *args, **kwargs: (frozenset(),))
    with principal.request_scope(authenticate("writer")):
        with pytest.raises(ValueError, match=REFUSED):
            connector_boundary.require_write(vault, path, content=b"{}", granted=True)


@pytest.mark.parametrize("component", ["", ".", ".."])
@pytest.mark.parametrize("folder", ["_Governance/curation", "_Schema/relation-reviews"])
def test_workflow_state_paths_reject_noncanonical_components(folder, component):
    assert not policy.is_workflow_state_path(f"Knowledge Base/{folder}/{component}/record.json")


def test_a_noncanonical_review_path_does_not_inherit_workflow_write_authority(confined, vault):
    _, authenticate = confined
    with principal.request_scope(authenticate("writer")):
        with pytest.raises(ValueError, match=REFUSED):
            connector_boundary.require_write(
                vault, "Knowledge Base/_Schema/relation-reviews/../SKILL.md", content=b"# Changed\n",
            )


def test_a_registry_history_seal_does_not_extend_a_grant_to_an_arbitrary_page(confined, vault):
    from evermatter import vocabulary_auxiliaries
    from evermatter import vault as vault_module

    _, authenticate = confined
    registry_path = "Knowledge Base/_Schema/entity-types.yaml"
    primary = vault_module.PlannedWrite(vault / registry_path, "schema_version: 1\n")
    forged = vault_module.PlannedWrite(
        vault / SHARED_PAGE, "# Changed\n",
        guard=vault_module.PathGuard.capture(
            vault, SHARED_PAGE, leaf_policy="content",
            expected_content_hash=vault_module.content_hash((vault / SHARED_PAGE).read_text()),
        ),
    )
    manifest = vocabulary_auxiliaries.seal(vault, primary=primary, derived=(("registry-history", forged),))
    with principal.request_scope(authenticate("writer")):
        with pytest.raises(ValueError, match="VOCABULARY_AUXILIARY"):
            vault_module._validate_batch_write_access(
                vault, (primary, forged), auxiliary_manifest=manifest, granted_paths=frozenset({registry_path}),
            )


@pytest.mark.parametrize("recursive", [False, True])
@pytest.mark.parametrize("inbox", [False, True])
def test_folder_delete_refusal_matches_write_admission(confined, vault, inbox, recursive):
    """A nonrecursive folder outside the inbox fails write admission; admitted and recursive folders stay protected."""
    _, authenticate = confined
    folder = "Knowledge Base/Capture/folder" if inbox else "Knowledge Base/Notes/folder"
    child = vault / folder / "page.md"
    child.parent.mkdir(parents=True)
    child.write_text("# Page\n\nVisible text.\n", encoding="utf-8")

    answer = _call(vault, authenticate("writer"), "manage_memory_file", operation="delete", path=folder,
                   confirm=True, recursive=recursive)

    expected = "AUDIENCE_RESTRICTED" if inbox or recursive else REFUSED
    assert expected in answer.get("message", ""), answer
    assert child.is_file()


@pytest.mark.parametrize("door", ["edit", "append", "observe", "replace", "move-source", "move-destination",
                                  "delete", "create-overwrite"])
def test_every_write_door_answers_a_read_only_page_as_a_hidden_or_absent_one(confined, vault, door):
    """One door per write kind: the page the writer reads but may not write, a withheld page and an absent one answer alike."""
    _, authenticate = confined
    writer = authenticate("writer")

    def request(path: str) -> tuple[str, dict[str, Any]]:
        return {
            "edit": _edit(path),
            "append": ("manage_memory_file", {"operation": "append", "path": path, "content": "More text."}),
            "observe": ("observe_memory", {"path": path, "operation": "add", "category": "finding", "content": "New."}),
            "replace": ("replace_memory", {"old_path": path, "content": "Replacement.\n", "title": "Replaced Page",
                                           "reason": "supersede"}),
            "move-source": ("manage_memory_file", {"operation": "move", "old_path": path,
                                                   "new_path": "Knowledge Base/Capture/moved.md"}),
            "move-destination": ("manage_memory_file", {"operation": "move", "old_path": OWN_PAGE, "new_path": path}),
            "delete": ("manage_memory_file", {"operation": "delete", "path": path, "confirm": True}),
            "create-overwrite": ("manage_memory_file", {"operation": "create", "path": path,
                                                        "content": "# New\n\nText.\n", "overwrite": True}),
        }[door]

    snapshot = {path: (vault / path).read_bytes() for path in (SHARED_PAGE, PRIVATE, OWN_PAGE)}
    answers = {
        label: _call(vault, writer, *request(path)[:1], **request(path)[1])
        for label, path in (("read-only", SHARED_PAGE), ("withheld", PRIVATE),
                            ("absent", "Knowledge Base/Notes/absent.md"))
    }

    assert all(_refused(answer) for answer in answers.values()), answers
    assert {path: (vault / path).read_bytes() for path in snapshot} == snapshot


ACCESS_FILE = "Knowledge Base/_access.yaml"
_ACCESS_FILE_DOORS = {
    "delete": {"operation": "delete", "path": ACCESS_FILE, "confirm": True},
    "delete under another case": {"operation": "delete", "path": "Knowledge Base/_ACCESS.yaml", "confirm": True},
    "delete through a link": {"operation": "delete", "path": "Knowledge Base/Notes/link.yaml", "confirm": True},
    "append": {"operation": "append", "path": ACCESS_FILE, "content": "note: more"},
    "overwrite": {"operation": "create", "path": ACCESS_FILE, "content": "excluded: []\n", "overwrite": True},
    "move away": {"operation": "move", "old_path": ACCESS_FILE, "new_path": "Knowledge Base/Notes/rules.yaml"},
    "move onto": {"operation": "move", "old_path": "Knowledge Base/Notes/spare.yaml", "new_path": ACCESS_FILE},
}


@pytest.fixture
def ruled(vault, tmp_path, monkeypatch):
    """A vault whose access file excludes a folder, and a writer whose scope covers the whole knowledge base."""
    (vault / "Knowledge Base/Notes/Closed").mkdir(parents=True)
    (vault / "Knowledge Base/Notes/Closed/hidden.md").write_text("# Hidden\n\nhidden text\n", encoding="utf-8")
    (vault / "Knowledge Base/Notes/spare.yaml").write_text("excluded: []\n", encoding="utf-8")
    (vault / ACCESS_FILE).write_text("excluded:\n  - Notes/Closed\n", encoding="utf-8")
    writer = grant_writer(vault, tmp_path, monkeypatch, writable_paths=["**"], capture_paths=["Knowledge Base"])
    return writer("external")


@pytest.mark.parametrize("door", _ACCESS_FILE_DOORS)
def test_a_restricted_writer_cannot_change_the_access_file(ruled, vault, door):
    """The access file limits the writer, so no writable scope admits it, whatever the operation or the spelling."""
    before = (vault / ACCESS_FILE).read_bytes()
    if door == "delete through a link":
        (vault / "Knowledge Base/Notes/link.yaml").symlink_to(vault / ACCESS_FILE)

    answer = _call(vault, ruled, "manage_memory_file", **_ACCESS_FILE_DOORS[door])

    assert (vault / ACCESS_FILE).read_bytes() == before
    assert _refused(answer), answer


_STAND_INS = {
    "file": {"operation": "create", "path": ACCESS_FILE, "content": "excluded: []\n"},
    "folder": {"operation": "create", "path": ACCESS_FILE, "kind": "dir"},
    "file below it": {"operation": "create", "path": f"{ACCESS_FILE}/page.md", "content": "# Page\n\nText.\n"},
    "folder below it": {"operation": "create", "path": f"{ACCESS_FILE}/folder", "kind": "dir"},
    "folder past it": {"operation": "create", "path": f"{ACCESS_FILE}/../Notes/new", "kind": "dir"},
    "folder past it on windows": {
        "operation": "create", "path": "Knowledge Base\\_ACCESS.yaml\\..\\Notes\\new", "kind": "dir"},
    "move below it": {"operation": "move", "old_path": "Knowledge Base/Notes/spare.yaml",
                      "new_path": f"{ACCESS_FILE}/spare.yaml"},
}


@pytest.mark.parametrize("stand_in", _STAND_INS)
def test_a_restricted_writer_puts_nothing_in_the_place_of_an_absent_access_file(ruled, vault, stand_in):
    """A folder there cannot be read as rules, so it would close every page to everybody."""
    (vault / ACCESS_FILE).unlink()

    answer = _call(vault, ruled, "manage_memory_file", **_STAND_INS[stand_in])

    assert "_access.yaml" not in [name.casefold() for name in os.listdir(vault / "Knowledge Base")]
    assert _refused(answer), answer


@pytest.mark.parametrize("operation", ["append", "delete"])
def test_a_restricted_writer_cannot_change_the_file_that_the_access_file_links_to(ruled, vault, operation):
    rules = vault / "Knowledge Base/Notes/rules.yaml"
    (vault / ACCESS_FILE).rename(rules)
    (vault / ACCESS_FILE).symlink_to(rules)
    before = rules.read_bytes()
    request = {"append": {"content": "note: more"}, "delete": {"confirm": True}}[operation]

    answer = _call(vault, ruled, "manage_memory_file", operation=operation, path="Knowledge Base/Notes/rules.yaml", **request)

    assert rules.read_bytes() == before
    assert _refused(answer), answer


@pytest.mark.parametrize("who", ["writer", "owner"])
def test_a_page_named_after_the_access_file_moves_alone(ruled, vault, who):
    before = (vault / ACCESS_FILE).read_bytes()
    caller = ruled if who == "writer" else principal.owner_principal(surface="mcp")
    created = _call(vault, caller, "manage_memory_file", operation="create", path=f"{ACCESS_FILE}.md",
                    content="# Rules\n\nText.\n")
    assert (vault / f"{ACCESS_FILE}.md").is_file(), created

    moved = _call(vault, caller, "manage_memory_file", operation="move", old_path=f"{ACCESS_FILE}.md",
                  new_path="Knowledge Base/Notes/moved.yaml.md")

    assert (vault / "Knowledge Base/Notes/moved.yaml.md").is_file(), moved
    assert (vault / ACCESS_FILE).read_bytes() == before
    assert not (vault / "Knowledge Base/Notes/moved.yaml").exists()


def _describe(vault, name, raw):
    """A page that names the file as its original, with the hash and the size of `raw`."""
    (vault / f"{name}.md").write_text(
        f"---\ntype: source\nevidence_file: {name}\nbinary_sha256: {hashlib.sha256(raw).hexdigest()}\n"
        f"binary_size: {len(raw)}\n---\nText.\n", encoding="utf-8")


@pytest.mark.parametrize(("name", "leaves"), [(ACCESS_FILE, False), ("Knowledge Base/Notes/spare.yaml", True)])
def test_the_access_file_never_leaves_the_disk_for_a_media_store(ruled, vault, name, leaves):
    _describe(vault, name, (vault / name).read_bytes())

    assert originals.original_state(vault, vault / name).offloadable is leaves


@pytest.mark.parametrize("name", [ACCESS_FILE, "Knowledge Base/Notes/other.yaml"])
def test_the_check_of_the_originals_never_replaces_the_access_file(ruled, vault, tmp_path, monkeypatch, name):
    """The check restores a damaged original from a file with the recorded hash. The access file is no original."""
    monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", raising=False)
    monkeypatch.setattr("evermatter.machine_paths.journal_home", lambda _name: tmp_path / "user-state")
    copy = "Knowledge Base/Notes/spare.yaml"
    recorded = (vault / copy).read_bytes()
    if name != ACCESS_FILE:
        (vault / name).write_text("excluded:\n  - Notes/Closed\n", encoding="utf-8")
    before = (vault / name).read_bytes()
    _describe(vault, copy, recorded)
    _describe(vault, name, recorded)

    for _ in range(2):  # The first pass can only find the damage.
        original_fixity.walk(vault)
        original_fixity.run_pass(vault)

    assert (vault / name).read_bytes() == (before if name == ACCESS_FILE else recorded)


@pytest.mark.parametrize(("name", "stays"), [(ACCESS_FILE, True), ("Knowledge Base/Notes/spare.yaml", False)])
def test_the_conversion_to_shared_originals_leaves_the_access_file(ruled, vault, monkeypatch, name, stays):
    monkeypatch.setattr(artifact_lifecycle, "_supported", frozenset(artifact_lifecycle.LIFECYCLE_IDS))
    _describe(vault, name, (vault / name).read_bytes())

    with principal.library_scope():
        plan = original_conversion.convert(vault)
        original_conversion.convert(vault, dry_run=False, plan_id=plan["plan_id"])

    assert (vault / name).exists() is stays


@pytest.mark.parametrize("spelling", [
    "Knowledge Base\\_access.yaml",
    "Knowledge Base\\.\\_access.yaml",
    "Knowledge Base/Notes/../_access.yaml",
    "knowledge base/_ACCESS.yaml", "Knowledge Base/_access.yaml/rules.md",
    "Knowledge Base/_acc\u200cess.yaml", "Knowledge Base/_access\ufe0f.yaml", "Knowledge Base/_acc\u034fess.yaml",
    "Knowledge Base/\u3164_access.yaml", "Knowledge Base/_access\U000e0100.yaml", "Knowledge Base/_áccess.yaml", "Knowledge\ufe0f Base/_access.yaml",
    "Knowledge Base/_access.yaml.", "Knowledge Base/_access.yaml::$DATA", "Knowledge Base./_access.yaml /rules",
    "Knowledge Base/_access.yaml/../Notes/new", "Knowledge Base/Notes/../_access.yaml/../Notes",
])
def test_each_spelling_that_a_disk_accepts_is_the_access_file(vault, spelling):
    assert access.holds_access_rules(vault, spelling)
    other = spelling.replace("ess", "essed").replace("ESS", "ESSED")
    assert other != spelling
    assert not access.holds_access_rules(vault, other)


def test_another_name_of_the_managed_folder_leads_to_the_empty_place_of_the_access_file(vault):
    """As the folder's short name on Windows does. Only the disk knows such a name."""
    (vault / "KNOWLE~1").symlink_to(vault / "Knowledge Base", target_is_directory=True)
    (vault / "OTHER~1").symlink_to(vault / "Knowledge Base/Notes", target_is_directory=True)

    assert access.holds_access_rules(vault, "KNOWLE~1/_access.yaml")
    assert not access.holds_access_rules(vault, "OTHER~1/_access.yaml")


def test_the_rule_of_the_access_file_is_about_its_folder_too(vault):
    for path in ("_access.yaml", "Knowledge Base/Notes/_access.yaml", "Knowledge Base/_access.yaml.md", "Knowledge Base"):
        assert not access.holds_access_rules(vault, path), path


@pytest.mark.parametrize("spelling", [
    "Notes/rules.yaml", "Notes/RULES.yaml", "Notes/rules.yaml.", "Notes/ru\ufe0fles.yaml", "Notes/rules.yaml/x",
    "Notes/rules.yaml/../new",
])
def test_the_missing_target_of_the_access_file_is_the_place_of_the_rules(vault, spelling):
    """What fills that place is read as the rules, so it is refused as the empty place itself is."""
    (vault / ACCESS_FILE).symlink_to(vault / "Knowledge Base/Notes/rules.yaml")

    assert access.holds_access_rules(vault, f"Knowledge Base/{spelling}")
    assert not access.holds_access_rules(vault, f"Knowledge Base/{spelling}".replace("Notes/", "Notes/other-"))
    assert not access.holds_access_rules(vault, f"Knowledge Base/{spelling}".replace("Notes", "Sources"))


@pytest.mark.parametrize("request_", [
    {"path": "Knowledge Base/Notes/rules.yaml", "content": "excluded: []\n"},
    {"path": "Knowledge Base/Notes/RULES.yaml", "content": "excluded: []\n"},
    {"path": "Knowledge Base/Notes/rules.yaml/x", "kind": "dir"},
], ids=["file", "other case", "folder through it"])
def test_a_restricted_writer_puts_nothing_where_the_link_of_the_access_file_leads(ruled, vault, request_):
    (vault / ACCESS_FILE).unlink()
    (vault / ACCESS_FILE).symlink_to(vault / "Knowledge Base/Notes/rules.yaml")

    answer = _call(vault, ruled, "manage_memory_file", operation="create", **request_)

    assert "rules.yaml" not in [name.casefold() for name in os.listdir(vault / "Knowledge Base/Notes")]
    assert _refused(answer), answer


def test_a_page_that_the_store_serves_is_not_looked_for_on_the_disk(ruled, vault, monkeypatch):
    """A request reads such a page from the store alone. Any other path is still compared on the disk."""
    looked, samefile = [], Path.samefile
    monkeypatch.setattr(store_read, "serves", lambda _root, rel: ownership.classify(rel) is ownership.Ownership.PAGE)
    monkeypatch.setattr(Path, "samefile", lambda one, other: looked.append(one.name) or samefile(one, other))
    os.link(vault / ACCESS_FILE, vault / "Knowledge Base/_ACCES~1.YAM")

    assert not access.holds_access_rules(vault, "Knowledge Base/Notes/page.md")
    assert looked == []
    assert access.holds_access_rules(vault, "Knowledge Base/_ACCES~1.YAM")

    (vault / ACCESS_FILE).rename(vault / "Knowledge Base/Notes/rules.md")
    (vault / ACCESS_FILE).symlink_to(vault / "Knowledge Base/Notes/rules.md")
    assert access.holds_access_rules(vault, "Knowledge Base/Notes/rules.md")
    assert not access.holds_access_rules(vault, "Knowledge Base/Notes/page.md")
    assert "rules.md" not in looked and "page.md" not in looked


def test_an_access_file_that_links_to_itself_stops_no_other_path(vault):
    (vault / ACCESS_FILE).symlink_to(vault / ACCESS_FILE)

    assert access.holds_access_rules(vault, ACCESS_FILE)
    assert not access.holds_access_rules(vault, "Knowledge Base/Notes/page.md")


def test_a_second_name_that_the_disk_gives_the_access_file_is_the_access_file(ruled, vault):
    """As a short name on Windows, which `test_windows_path_alias_guard.py` asks a real disk for."""
    os.link(vault / ACCESS_FILE, vault / "Knowledge Base/_ACCES~1.YAM")
    (vault / "Knowledge Base/_OTHER~1.YAM").write_bytes((vault / ACCESS_FILE).read_bytes())

    assert access.holds_access_rules(vault, "Knowledge Base/_ACCES~1.YAM")
    assert not access.holds_access_rules(vault, "Knowledge Base/_OTHER~1.YAM")


def test_the_conversion_leaves_the_access_file_that_a_page_names_as_windows_does(
    ruled, vault, monkeypatch
):
    """Windows reads a backslash in a page's pointer as a separator, so the page binds the file."""
    supported = frozenset(artifact_lifecycle.LIFECYCLE_IDS)
    monkeypatch.setattr(artifact_lifecycle, "_supported", supported)
    monkeypatch.setattr(originals, "companion_paths", lambda relative: tuple(
        found.as_posix() for found in _sidecar_paths(PureWindowsPath(relative), protected=False)))
    raw = (vault / ACCESS_FILE).read_bytes()
    (vault / f"{ACCESS_FILE}.md").write_text(
        "---\ntype: source\nevidence_file: 'Knowledge Base\\_access.yaml'\n"
        f"binary_sha256: {hashlib.sha256(raw).hexdigest()}\n"
        f"binary_size: {len(raw)}\n---\nText.\n",
        encoding="utf-8")

    with principal.library_scope():
        plan = original_conversion.convert(vault)
        original_conversion.convert(vault, dry_run=False, plan_id=plan["plan_id"])

    assert (vault / ACCESS_FILE).read_bytes() == raw


@pytest.mark.parametrize(("folder", "allowed"), [
    ("Knowledge Base/Capture/new-folder", ("fenced-connector", "bound-non-owner", "unfenced-connector", "administration")),
    ("Knowledge Base/Notes/new-folder", ("unfenced-connector", "administration")),
])
def test_a_folder_is_created_only_where_the_writer_may_create_a_file(confined, vault, folder, allowed):
    _, authenticate = confined
    for kind, who in _writers(authenticate).items():
        answer = _call(vault, who, "manage_memory_file", operation="create", kind="dir", path=folder)

        assert (vault / folder).is_dir() == (kind in allowed), (kind, answer)
        assert _refused(answer) == (kind not in allowed), (kind, answer)
        if (vault / folder).is_dir():
            (vault / folder).rmdir()


def test_the_same_writer_still_writes_beside_the_access_file(ruled, vault):
    answer = _call(vault, ruled, "manage_memory_file", operation="append", path="Knowledge Base/Notes/spare.yaml",
                   content="note: more")

    assert not _refused(answer), answer
    assert "note: more" in (vault / "Knowledge Base/Notes/spare.yaml").read_text(encoding="utf-8")


def test_the_owner_still_changes_the_access_file(ruled, vault):
    answer = _call(vault, principal.owner_principal(surface="mcp"), "manage_memory_file", operation="append",
                   path=ACCESS_FILE, content="# note")

    assert "# note" in (vault / ACCESS_FILE).read_text(encoding="utf-8"), answer


def test_an_adoption_run_is_a_write_only_the_unrestricted_may_start(confined, vault):
    """`start` saves a run record in the Knowledge Base; a restricted writer's save is refused, so no run opens."""
    _, authenticate = confined
    runs = vault / "Knowledge Base/_Adoption/runs"

    refused = {
        kind: _call(vault, who, "adoption_studio", action="start", path="Knowledge Base/Notes")
        for kind, who in _writers(authenticate).items() if kind in ("fenced-connector", "bound-non-owner")
    }
    assert all(_refused(answer) for answer in refused.values()), refused
    assert not runs.exists()

    opened = _call(vault, principal.owner_principal(surface="cli"), "adoption_studio", action="start",
                   path="Knowledge Base/Notes")
    assert opened.get("run_id"), opened


def test_a_fenced_writer_cannot_declassify_its_own_page(confined, vault):
    """The page is writable before the write; bytes that would move it into another scope are refused."""
    _, authenticate = confined
    writer = authenticate("writer")
    before = (vault / OWN_PAGE).read_bytes()

    def patch(project: str) -> dict[str, Any]:
        return _call(vault, writer, "edit_memory", path=OWN_PAGE, why="reclassify",
                     operation={"kind": "patch_frontmatter", "field": "project", "value": project})

    into_other_matter = patch("private-project")
    out_of_matter = patch("shared-project")
    moved_out = _call(vault, writer, "manage_memory_file", operation="move", old_path=OWN_PAGE,
                      new_path=SHARED_PAGE.replace("shared", "moved"))

    assert all(_refused(answer) for answer in (into_other_matter, out_of_matter, moved_out)), (
        into_other_matter, out_of_matter, moved_out)
    assert (vault / OWN_PAGE).read_bytes() == before


def test_an_inbox_page_is_the_writers_and_the_owners_and_nobody_elses(confined, vault):
    """A writer's inbox page is named in its response; a sibling fenced connector never receives it."""
    _, authenticate = confined
    created = _call(vault, authenticate("writer"), *_create(NEW_INBOX_PAGE)[:1], **_create(NEW_INBOX_PAGE)[1])
    assert NEW_INBOX_PAGE in json.dumps(created)

    def visible_to(client: str) -> bool:
        with principal.request_scope(authenticate(client)):
            return egress.quick_page_visible(vault, NEW_INBOX_PAGE)

    assert [visible_to(client) for client in ("writer", "full", "sibling")] == [True, True, False]
    assert _refused(_call(vault, authenticate("sibling"), *_edit(NEW_INBOX_PAGE)[:1], **_edit(NEW_INBOX_PAGE)[1]))


def test_an_owner_page_keeps_exactly_the_membership_of_its_capture_path(confined, vault):
    """Even an unrestricted writer cannot put protected content into a capture path."""
    _, authenticate = confined
    page = "Knowledge Base/Capture/private.md"

    answer = _call(vault, authenticate("full"), "manage_memory_file", operation="create", path=page,
                   content="---\nproject: private-project\n---\nprivate text\n")

    assert _refused(answer), answer
    assert not (vault / page).exists()


def test_a_capture_page_has_a_membership_the_path_alone_gives(confined, vault):
    """The inbox is judged by its path: a page there is in the inbox scope and in no other."""
    assert membership.evaluate_path_selectors(vault, NEW_INBOX_PAGE, policy.load(vault)) == frozenset({INBOX})
    assert membership.evaluate_path_selectors(vault, PUBLIC, policy.load(vault)) == frozenset({RESIDUAL})


def test_a_vault_without_a_connector_configuration_keeps_every_callers_writes(vault, monkeypatch):
    """No policy and no connector configuration: a non-owner audience writes as before."""
    monkeypatch.delenv(connector_boundary.CONFIG_ENV, raising=False)
    stranger = principal.RequestPrincipal(audience_id=NON_OWNER, surface="mcp")
    page = vault / "Knowledge Base/Notes/open.md"
    page.write_text("---\nproject: open-project\n---\nopen text\n", encoding="utf-8")

    answer = _call(vault, stranger, *_edit("Knowledge Base/Notes/open.md")[:1], **_edit("Knowledge Base/Notes/open.md")[1])

    assert not _refused(answer), answer
    assert "edited text" in page.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The host configuration
# ---------------------------------------------------------------------------


def _ready(vault, config: Path, change) -> bool:
    data = json.loads(config.read_text())
    change(data)
    config.write_text(json.dumps(data))
    try:
        return connector_boundary.snapshot(vault) is not None
    except connector_boundary.BoundaryUnavailable:
        return False


def _client(data: dict, name: str) -> dict:
    return next(item for item in data["clients"] if item["client_id"] == name)


def _without_client(data: dict, name: str) -> None:
    data["clients"] = [item for item in data["clients"] if item["client_id"] != name]


def _writable_scope_the_client_denies(data: dict) -> None:
    _client(data, "writer")["writable_scope_ids"] = [SCOPE]


def _writable_scope_on_an_unfenced_client(data: dict) -> None:
    _without_client(data, "sibling")
    _client(data, "writer")["writable_scope_ids"] = []
    _client(data, "full")["writable_scope_ids"] = [INBOX]


def _writable_scope_readable_by_the_default_context(data: dict) -> None:
    _without_client(data, "sibling")
    data["default_denied_scope_ids"].remove(OWN)


def _writable_scope_readable_by_another_fenced_client(data: dict) -> None:
    _client(data, "sibling")["denied_scope_ids"].remove(OWN)


def _writable_scope_no_policy_defines(data: dict) -> None:
    _client(data, "writer")["writable_scope_ids"] = ["01ARZ3NDEKTSV4RRFFQ69G5FB3"]


def _writable_residual_scope(data: dict) -> None:
    _client(data, "writer").update(denied_scope_ids=[SCOPE], writable_scope_ids=[RESIDUAL])


def _residual_scope_missing_from_the_default_denied_set(data: dict) -> None:
    data["default_denied_scope_ids"].remove(RESIDUAL)
    for item in data["clients"]:
        if RESIDUAL in item["denied_scope_ids"]:
            item["denied_scope_ids"].remove(RESIDUAL)


@pytest.mark.parametrize("breach", [
    _writable_scope_the_client_denies,
    _writable_scope_on_an_unfenced_client,
    _writable_scope_readable_by_the_default_context,
    _writable_scope_readable_by_another_fenced_client,
    _writable_scope_no_policy_defines,
    _writable_residual_scope,
    _residual_scope_missing_from_the_default_denied_set,
], ids=lambda breach: breach.__name__.removeprefix("_"))
def test_the_host_refuses_a_configuration_that_breaks_a_writers_exclusivity(unarmed, vault, breach):
    """Each breach alone makes the boundary unavailable until the host repairs the file."""
    config, _ = unarmed
    valid = config.read_text()
    assert _ready(vault, config, lambda data: None)

    assert not _ready(vault, config, breach)

    config.write_text(valid)
    assert _ready(vault, config, lambda data: None)


def test_the_host_refuses_writable_scopes_in_a_vault_that_declares_no_residual_scope(unarmed, vault):
    """A writer's relation reviews name its inbox pages, so an open vault would serve them to everyone."""
    config, _ = unarmed
    scopes = vault / "Knowledge Base/_Governance/scopes"
    valid = config.read_text()
    residual_document = (scopes / "residual.yaml").read_text()

    def without_the_residual_scope(data: dict) -> None:
        data["default_denied_scope_ids"].remove(RESIDUAL)
        for item in data["clients"]:
            if RESIDUAL in item["denied_scope_ids"]:
                item["denied_scope_ids"].remove(RESIDUAL)

    def and_without_writable_scopes(data: dict) -> None:
        without_the_residual_scope(data)
        for item in data["clients"]:
            item["writable_scope_ids"] = []

    (scopes / "residual.yaml").unlink()
    assert not _ready(vault, config, without_the_residual_scope)
    config.write_text(valid)
    assert _ready(vault, config, and_without_writable_scopes), "only the writable scopes were refused"

    (scopes / "residual.yaml").write_text(residual_document)
    config.write_text(valid)
    assert _ready(vault, config, lambda data: None)


# ---------------------------------------------------------------------------
# Recaps
# ---------------------------------------------------------------------------

_OWNER_KEY = "ep-" + "a1" * 16
_WRITER_KEY = "ep-" + "b2" * 16


def _record_recap(vault: Path, who, key: str, subject: str) -> dict:
    with principal.request_scope(who):
        return writer_lease.invoke_command(
            _COMMANDS["episode_memory"], vault, schema_module.load_source_schema(vault),
            action="record", episode=key, subject=subject,
            summary=f"{subject}: what was settled.", worked_on=[f"Worked on {subject}"],
        )


def test_a_fenced_connectors_recap_lands_in_its_inbox_and_only_it_and_the_owner_receive_it(confined, vault):
    """The owner's recap stays in the shared folder and is closed to a fenced connector, as the writer's is to a sibling."""
    _, authenticate = confined
    owner_recap = _record_recap(vault, authenticate("full"), _OWNER_KEY, "Harbor lamp purchase")
    writer_recap = _record_recap(vault, authenticate("writer"), _WRITER_KEY, "Garden path layout")
    owner_path, writer_path = owner_recap["source"]["path"], writer_recap["source"]["path"]

    assert owner_path.startswith("Knowledge Base/Sources/Episodes/")
    assert writer_path.startswith(f"{SOURCES_INBOX}/Episodes/")

    def sees(client: str, path: str) -> bool:
        with principal.request_scope(authenticate(client)):
            return egress.quick_page_visible(vault, path)

    assert {client: (sees(client, owner_path), sees(client, writer_path)) for client in ("full", "writer", "sibling")} == {
        "full": (True, True), "writer": (False, True), "sibling": (False, False)}


@pytest.mark.usefixtures("anchors_packet")  # the rollback packet names each recap; maps is the default
def test_recent_context_serves_each_connector_only_the_recaps_it_may_read(confined, vault):
    from evermatter import find, lexstore, working_set_index, working_set_runtime

    _, authenticate = confined
    _record_recap(vault, authenticate("full"), _OWNER_KEY, "Harbor lamp purchase")
    _record_recap(vault, authenticate("writer"), _WRITER_KEY, "Garden path layout")
    find.clear_cache()
    lexstore.ensure_fresh(vault)
    working_set_runtime.reset_caches_for_tests()
    working_set_index.WorkingSetIndex(vault).rebuild()

    def recaps(client: str) -> set[str]:
        with principal.request_scope(authenticate(client)):
            packet = commands.op_activate_context(vault, turn="What did we settle about the lamp and the garden path?")
        recent = packet["recent_context"]
        entries = recent["entries"] if isinstance(recent, dict) else recent
        return {entry["episode"] for entry in entries if entry.get("why") == "episode"}

    assert {client: recaps(client) for client in ("full", "writer", "sibling")} == {
        "full": {_OWNER_KEY, _WRITER_KEY}, "writer": {_WRITER_KEY}, "sibling": set()}


def test_a_recap_by_a_non_owner_with_no_client_entry_is_refused(confined, vault):
    _, authenticate = confined
    stranger = _writers(authenticate)["unbound-non-owner"]

    with pytest.raises(ValueError, match="WRITE_REFUSED"):
        _record_recap(vault, stranger, _WRITER_KEY, "Garden path layout")

    assert not (vault / SOURCES_INBOX).exists()


# ---------------------------------------------------------------------------
# Twin worlds
# ---------------------------------------------------------------------------


def _twin_vaults(unarmed, vault, tmp_path, monkeypatch) -> dict[str, Path]:
    """World A holds a hidden unclassified page and a hidden other-matter page; world B holds neither."""
    import shutil

    from evermatter import find, lexstore, working_set_index, working_set_runtime

    inbox_page = vault / "Knowledge Base/Capture/mine.md"
    inbox_page.parent.mkdir(parents=True, exist_ok=True)
    inbox_page.write_text("---\nproject: public-project\n---\nmy own capture text\n", encoding="utf-8")
    twin = tmp_path / "twin"
    shutil.copytree(vault, twin)
    (twin / PUBLIC).unlink()
    (twin / PRIVATE).unlink()
    for root in (vault, twin):
        monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
        authority = state_migration.assert_offline_migration_authority(source="twin world stop window")
        state_migration.arm_connector_boundary_offline(root, authority=authority)
        find.clear_cache()
        lexstore.ensure_fresh(root)
        working_set_runtime.reset_caches_for_tests()
        working_set_index.WorkingSetIndex(root).rebuild()
    return {"A": vault, "B": twin}


def _twin_probes() -> dict[str, tuple[str, dict[str, Any]]]:
    return {
        "search-withheld": ("ask_memory", {"query": "protected canary"}),
        "search-unclassified": ("ask_memory", {"query": "public information"}),
        "search-own": ("ask_memory", {"query": "own text"}),
        "read-withheld": ("read_memory", {"path": PRIVATE}),
        "read-unclassified": ("read_memory", {"path": PUBLIC}),
        "browse-root": ("browse_memory", {"mode": "list", "path": ""}),
        "browse-overview": ("browse_memory", {"mode": "overview"}),
        "recent-context": ("activate_context", {"turn": "What did we settle about the protected canary and public information?"}),
        "edit-withheld": _edit(PRIVATE),
        "edit-unclassified": _edit(PUBLIC),
        "create-where-a-hidden-page-sits": _create(PUBLIC),
    }


@pytest.mark.parametrize("kind", ["fenced-connector", "bound-non-owner"])
def test_a_restricted_client_cannot_tell_a_hidden_page_from_an_absent_one(unarmed, vault, tmp_path, monkeypatch, kind):
    """Search, read, browse, recent context and every write door answer alike with and without the hidden pages."""
    _, authenticate = unarmed
    worlds = _twin_vaults(unarmed, vault, tmp_path, monkeypatch)
    answers: dict[str, dict[str, Any]] = {}
    for label, root in worlds.items():
        monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(root))
        egress.clear_decision_memo()
        membership.clear_memo()
        who = _writers(authenticate)[kind]
        answers[label] = {probe: _call(root, who, command, **arguments)
                          for probe, (command, arguments) in _twin_probes().items()}

    identifiers = [answer["recent-context"]["served_context_id"] for answer in answers.values()]
    assert len(set(identifiers)) == 2, "composition identifiers are fresh for every response"
    for answer in answers.values():
        answer["recent-context"]["served_context_id"] = "<composition-id>"
    assert answers["A"] == answers["B"]
    # The twin test proves nothing if the client sees nothing: it still reads its own matter and its own capture.
    assert OWN_PAGE in json.dumps(answers["A"]["search-own"])
    assert OWN_PAGE in json.dumps(answers["A"]["browse-overview"])
    assert "Knowledge Base/Capture/mine.md" in json.dumps(answers["A"]["browse-overview"])
    assert all(_refused(answers["A"][probe]) for probe in ("edit-withheld", "edit-unclassified",
                                                          "create-where-a-hidden-page-sits"))


def test_a_fenced_recaps_unknown_and_withheld_about_refs_are_dropped_alike(confined, vault):
    """A fenced recorder cannot tell from its recap whether an `about` ref is absent or withheld from it."""
    from evermatter import memory_refs

    _, authenticate = confined
    ids = {SHARED_PAGE: "11111111-1111-4111-8111-111111111111", PRIVATE: "22222222-2222-4222-8222-222222222222"}
    for path, memory_id in ids.items():
        page = vault / path
        page.write_text(page.read_text(encoding="utf-8").replace("---\n", f"---\nexomem_id: {memory_id}\n", 1),
                        encoding="utf-8")
    seen, withheld, absent = (memory_refs.memory_ref(memory_id)
                              for memory_id in (*ids.values(), "33333333-3333-4333-8333-333333333333"))

    def record(key: str, about: str) -> dict:
        with principal.request_scope(authenticate("writer")):
            return writer_lease.invoke_command(
                _COMMANDS["episode_memory"], vault, schema_module.load_source_schema(vault),
                action="record", episode=key, subject="Garden path layout", summary="What was settled.",
                worked_on=["Worked on the path"], about=[about],
            )

    kept, hidden, missing = (record("ep-" + digit * 16, ref) for digit, ref in
                             (("c3", seen), ("d4", withheld), ("e5", absent)))

    assert [result["about_skipped"] for result in (kept, hidden, missing)] == [0, 1, 1]
    assert {key: hidden[key] for key in ("about_skipped", "ledger", "idempotent")} == {
        key: missing[key] for key in ("about_skipped", "ledger", "idempotent")}


def test_an_unclassifiable_visible_label_refuses_only_the_writes_that_depend_on_it(unarmed, vault):
    """A writable page whose status label the writer cannot classify blocks no unrelated edit.

    An edit of another page still succeeds; an edit whose relation touches the unclassifiable
    page refuses with the shared unavailable error. This catches a corpus-wide refusal of every
    restricted edit, and a relaxation that judges a relation without its endpoint's class.
    """
    from evermatter.edit import edit
    from evermatter.lifecycle_statuses import ClassificationUnavailable

    _, authenticate = unarmed
    notes = vault / "Knowledge Base/Notes/Insights"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / "shelved.md").write_text(
        "---\ntype: insight\nproject: own-matter\nstatus: shelved\n---\n"
        "# Shelved\n\n- [decision] Pause the archive migration.\n", encoding="utf-8",
    )
    (notes / "linked.md").write_text(
        "---\ntype: insight\nproject: own-matter\nstatus: active\n---\n"
        "# Linked\n\n- [decision] Keep retry windows bounded.\n\n## Relations\n- supports [[shelved]]\n",
        encoding="utf-8",
    )
    with principal.request_scope(authenticate("writer")):
        edit(vault, path=OWN_PAGE, why="correct own note", old_string="own text", new_string="corrected own text")
        with pytest.raises(ClassificationUnavailable):
            edit(vault, path="Knowledge Base/Notes/Insights/linked.md", why="tighten the decision",
                 old_string="bounded.", new_string="tightly bounded.")
    assert "corrected own text" in (vault / OWN_PAGE).read_text()
    assert "tightly" not in (notes / "linked.md").read_text()


def test_a_restricted_writers_label_checks_resolve_the_state_directory_once_not_per_page(unarmed, vault, monkeypatch):
    """Scale property: a restricted edit classifies every page that carries a custom status, and each classification
    used to admit the registry overlay again, resolving the vault state directory again. The cost of N pages must stay
    flat after the first, and each page must still answer as before: unclassified for a caller denied the overlay."""
    from evermatter import lifecycle_statuses, state_paths

    _, authenticate = unarmed
    resolutions = 0
    real = state_paths.vault_state_dir

    def counted(root):
        nonlocal resolutions
        resolutions += 1
        return real(root)

    frontmatter = {"type": "insight", "project": "own-matter", "status": "shelved"}
    with principal.request_scope(authenticate("writer")):
        basis = lifecycle_statuses.Basis(vault)
        monkeypatch.setattr(state_paths, "vault_state_dir", counted)
        answers = []
        for index in range(40):
            answers.append(basis.classify("shelved", path=f"Knowledge Base/Notes/Insights/shelved-{index}.md",
                                          frontmatter=frontmatter))
            if index == 0:
                after_the_first = resolutions
    assert after_the_first > 0
    assert resolutions == after_the_first
    assert {answer.lifecycle_class for answer in answers} == {None}


# ---------------------------------------------------------------------------
# Side effects, workflow state and generated destinations
# ---------------------------------------------------------------------------

LOG = "Knowledge Base/log.md"
TOP_INDEX = "Knowledge Base/index.md"
READABLE_SOURCE = "Knowledge Base/Sources/Shared/shared-original.md"
WITHHELD_SOURCE = "Knowledge Base/Sources/Private/private-original.md"
ABSENT_SOURCE = "Knowledge Base/Sources/Private/absent-original.md"


def _original(vault: Path, path: str) -> bytes:
    page = vault / path
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(
        f"---\ntype: source\nexomem_id: {uuid.uuid4()}\ningested_into: []\n---\n"
        "# Original\n\nCaptured original text.\n", encoding="utf-8")
    find.clear_cache()
    lexstore.ensure_fresh(vault)
    return page.read_bytes()


ANCHOR = "Knowledge Base/Notes/Insights/anchor.md"


def _remember(vault: Path, who, title: str, **kwargs: Any) -> Any:
    """Remember an insight that relates to a shared active insight, which a note needs to be written."""
    anchor = vault / ANCHOR
    if not anchor.exists():
        anchor.parent.mkdir(parents=True, exist_ok=True)
        anchor.write_text("---\ntype: insight\nstatus: active\nproject: shared-project\n---\n# Anchor\n\nShared anchor text.\n", encoding="utf-8")
    content = ("## Finding\n\nA durable conclusion.\n\n## Observations\n\n- [finding] One bath runs every stage. ^bath\n\n"
               f"## Relations\n\n- supports [[{ANCHOR.removesuffix('.md')}]]\n")
    return _call(vault, who, "remember", content=content, title=title, note_type="insight", **kwargs)


@pytest.fixture
def citing(vault, tmp_path, monkeypatch):
    """A path-only world, because a Source is cited through a path-only release that a semantic selector leaves undecided.

    The writer reads `Sources/Shared/` without writing it, is fenced from `Sources/Private/`, and
    writes one inbox per tree. Returns the principal of that writer.
    """
    governance = vault / "Knowledge Base/_Governance"
    (governance / "scopes").mkdir(parents=True, exist_ok=True)
    (governance / "rules").mkdir(parents=True, exist_ok=True)
    for scope, folder in ((SHARED_SOURCES, "Shared"), (PRIVATE_SOURCES, "Private")):
        (governance / "scopes" / f"sources-{folder.lower()}.yaml").write_text(
            f'governance_version: 1\nid: {scope}\npaths: ["Sources/{folder}/**"]\n', encoding="utf-8")
    (governance / "rules" / "sources-shared.yaml").write_text(
        f"governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB4\nscope_ids: [\"{SHARED_SOURCES}\"]\n"
        f"audience: external\nceiling: {egress.LEVEL_FULL}\n", encoding="utf-8")
    return grant_writer(vault, tmp_path, monkeypatch, writable_paths=list(INBOX_GLOBS), capture_paths=list(INBOX_FOLDERS),
                        protected=[PRIVATE_SOURCES])("external")


def _capture_source(vault: Path, who, title: str) -> dict:
    with principal.request_scope(who):
        return writer_lease.invoke_command(
            _COMMANDS["capture_source"], vault, schema_module.load_source_schema(vault),
            title=title, content="Captured original text.", source_kind="session")


def test_a_fenced_client_cites_a_readable_source_it_may_not_write(citing, vault):
    """The note is written, the Source keeps its bytes, and the answer names the skipped back-reference."""
    source_before = _original(vault, READABLE_SOURCE)

    answer = _remember(vault, citing, "Cites a shared original", sources=[READABLE_SOURCE.removesuffix(".md")])

    assert "__error__" not in answer, answer
    assert any("ingested_into back-ref skipped for 1 cited source" in warning for warning in answer["warnings"]), answer["warnings"]
    assert (vault / READABLE_SOURCE).read_bytes() == source_before


def test_a_withheld_source_cited_by_a_fenced_client_answers_as_a_missing_one(citing, vault):
    """The writer learns nothing about a Source it cannot read: the refusal matches a citation of a missing one."""
    source_before = _original(vault, WITHHELD_SOURCE)

    withheld = _remember(vault, citing, "Cites one original", sources=[WITHHELD_SOURCE.removesuffix(".md")])
    missing = _remember(vault, citing, "Cites another original", sources=[ABSENT_SOURCE.removesuffix(".md")])

    assert withheld == missing
    assert "UNRESOLVED_SOURCE_CITATION" in withheld["message"], withheld
    assert (vault / WITHHELD_SOURCE).read_bytes() == source_before


def test_inbox_creation_leaves_the_activity_log_and_the_top_index_unchanged(confined, vault):
    """Each generated destination skips the shared log and index; the owner's create still writes them."""
    _, authenticate = confined
    writer = authenticate("writer")
    watched = {path: (vault / path).read_bytes() for path in (LOG, TOP_INDEX)}

    created = _call(vault, writer, *_create(NEW_INBOX_PAGE)[:1], **_create(NEW_INBOX_PAGE)[1])
    remembered = _remember(vault, writer, "A note from the inbox")
    captured = _capture_source(vault, writer, "A capture from the inbox")

    assert "__error__" not in created and "__error__" not in remembered, (created, remembered)
    assert captured["path"].startswith(SOURCES_INBOX)
    assert {path: (vault / path).read_bytes() for path in watched} == watched
    owner_created = _call(vault, principal.owner_principal(surface="cli"), "manage_memory_file", operation="create",
                          path="Knowledge Base/Notes/owner-page.md", content="# Owner page\n\nOwner text.\n")
    assert not _refused(owner_created), owner_created
    assert (vault / LOG).read_bytes() != watched[LOG]


def test_a_fenced_remember_lands_in_the_notes_inbox_and_an_owners_stays_in_its_folder(confined, vault):
    _, authenticate = confined

    fenced = _remember(vault, authenticate("writer"), "A fenced insight")
    unfenced = _remember(vault, authenticate("full"), "An unfenced insight")

    assert fenced["path"].startswith(f"{NOTES_INBOX}/Insights/"), fenced
    assert unfenced["path"].startswith("Knowledge Base/Notes/Insights/"), unfenced


def test_a_fenced_client_completes_a_note_that_has_no_typed_relation_in_its_inbox(confined, vault):
    """The draft comes back intact for a creation in the writer's own inbox, so `reviewed_none` can be issued on it.

    A free slot in another client's inbox, or outside every inbox, stays unavailable to the writer.
    """
    _, authenticate = confined
    writer, sibling = authenticate("writer"), authenticate("sibling")
    creation = dict(
        content="## Finding\n\nA durable conclusion.\n\n## Observations\n\n- [finding] One bath runs every stage. ^bath\n",
        title="A note with no typed relation", note_type="insight")

    blocked = _call(vault, writer, "remember", **creation)
    draft = _call(vault, writer, "remember", **creation, validate_only=True)
    written = _call(vault, writer, "remember", **creation, draft_id=draft.get("draft_id"), draft_hash=draft.get("draft_hash"),
                    draft_token=draft.get("draft_token"), relation_disposition="reviewed_none",
                    relation_review_hash=draft.get("draft_hash"),
                    relation_review_reason="A free-standing conclusion; no other page relates to it.")

    assert "RELATION_DISPOSITION_MISSING" in blocked["message"], blocked
    assert draft.get("destination", "").startswith(f"{NOTES_INBOX}/Insights/"), draft
    assert written.get("path") == draft["destination"], written
    assert (vault / written["path"]).is_file()
    free_slot = NEW_INBOX_PAGE
    with principal.request_scope(writer):
        assert egress.content_permits(vault, free_slot, writer)
        assert not egress.content_permits(vault, NEW_OUTSIDE_PAGE, writer)
    with principal.request_scope(sibling):
        assert not egress.content_permits(vault, free_slot, sibling)


def test_a_fenced_source_capture_under_the_sources_inbox_can_be_cited(citing, vault):
    """The captured Source is in the writer's own inbox, so its back-reference is written, not skipped."""
    writer = citing
    captured = _capture_source(vault, writer, "A fenced capture")
    path = captured["path"]
    assert path.startswith(f"{SOURCES_INBOX}/")

    answer = _remember(vault, writer, "Cites its own capture", sources=[path.removesuffix(".md")])

    assert "__error__" not in answer, answer
    assert not any("back-ref skipped" in warning for warning in answer.get("warnings", [])), answer
    assert answer["path"].removesuffix(".md").rsplit("/", 1)[1] in (vault / path).read_text(encoding="utf-8")


def test_a_fenced_episode_records_prepares_and_resumes_without_touching_policy(confined, vault, monkeypatch):
    """The journal under the governance tree is workflow state; no policy document or manifest changes."""
    from evermatter import episode_workflow

    monkeypatch.setenv(episode_workflow.ENABLE_ENV, "1")
    _, authenticate = confined
    governance = vault / "Knowledge Base/_Governance"
    curation = governance / "curation"
    policy_before = {path: path.read_bytes() for path in governance.rglob("*")
                     if path.is_file() and curation not in path.parents}
    leaf = {"leaf_key": "write", "effect_revision": 1, "kind": "create-note", "args": {
        "title": "Steady bath model", "slug": "steady-bath-model", "content": (
            "## Observations\n\n- [finding] One bath. ^bath\n\n"
            f"## Relations\n\n- supports [[{OWN_NOTE.removesuffix('.md')}]]\n")}}
    proposal = {"route": "focused_note", "alternatives": [], "evidence": "complete", "title": "Steady bath model",
                "reason": "A named model none of the existing pages own.", "leaves": [leaf]}

    def episode(**kwargs: Any) -> dict:
        with principal.request_scope(authenticate("writer")):
            return commands.op_episode_memory(vault, schema_module.load_source_schema(vault), episode=_WRITER_KEY, **kwargs)

    recorded = episode(action="record", subject="Dye bath", summary="What was settled.", worked_on=["Worked on the bath"])
    episode(action="prepare", candidate="model", proposal=proposal)
    reviewed = episode(action="disposition", candidate="model", disposition="routed", reason="Reviewed.")
    resumed = episode(action="resume", input_revision=1, journal_digest=reviewed["journal_digest"])

    assert recorded["source"]["path"].startswith(f"{SOURCES_INBOX}/Episodes/")
    assert resumed["status"] == "ok", (resumed["blocked"], resumed["stale"])
    assert all(item["path"].startswith(f"{NOTES_INBOX}/") for item in resumed["executed"]), resumed["executed"]
    assert any(path.is_file() for path in curation.rglob("*"))
    assert {path: path.read_bytes() for path in policy_before} == policy_before


def test_a_move_skips_the_linkers_the_writer_may_not_write_and_names_only_the_readable_ones(confined, vault):
    """A readable linker it cannot write is skipped with a warning; a withheld linker leaves the answer as if absent."""
    _, authenticate = confined
    writer = authenticate("writer")
    inbox = vault / NOTES_INBOX
    inbox.mkdir(parents=True, exist_ok=True)
    for name in ("moved-a", "moved-b", "moved-c"):
        (inbox / f"{name}.md").write_text(f"Inbox text of {name}.\n", encoding="utf-8")
    visible = vault / "Knowledge Base/Notes/visible-linker.md"
    visible.write_text(f"---\nproject: shared-project\n---\nSee [[{NOTES_INBOX}/moved-a]].\n", encoding="utf-8")
    hidden = vault / "Knowledge Base/Notes/hidden-linker.md"
    hidden.write_text(f"---\nproject: private-project\n---\nSee [[{NOTES_INBOX}/moved-b]].\n", encoding="utf-8")
    visible_before, hidden_before = visible.read_bytes(), hidden.read_bytes()
    find.clear_cache()
    lexstore.ensure_fresh(vault)

    def move(name: str, **preview: Any) -> Any:
        return _call(vault, writer, "manage_memory_file", operation="move",
                     old_path=f"{NOTES_INBOX}/{name}.md", new_path=f"{NOTES_INBOX}/Archive/{name}.md", **preview)

    previews = {name: move(name, validate_only=True) for name in ("moved-a", "moved-b", "moved-c")}
    with_visible, with_hidden, with_none = move("moved-a"), move("moved-b"), move("moved-c")

    assert all("__error__" not in answer for answer in (with_visible, with_hidden, with_none)), (
        with_visible, with_hidden, with_none)
    assert any("1 visible linking page(s) outside your write scope" in warning for warning in with_visible.get("warnings", [])), json.dumps(with_visible)
    def shape(answer: dict, name: str) -> str:
        return json.dumps({key: value for key, value in answer.items() if key != "request_id"},
                          sort_keys=True).replace(name, "<name>")

    assert shape(with_hidden, "moved-b") == shape(with_none, "moved-c")
    assert (visible.read_bytes(), hidden.read_bytes()) == (visible_before, hidden_before)
    # A preview names the same pages, and its digest binds no repoint of a withheld page.
    assert previews["moved-a"]["referrers"] == [
        {"path": "Knowledge Base/Notes/visible-linker.md", "outcome": "unchanged: keeps the old path"}]
    digests = {name: previews[name].pop("preview_digest") for name in ("moved-b", "moved-c")}
    assert shape(previews["moved-b"], "moved-b") == shape(previews["moved-c"], "moved-c")
    assert digests["moved-b"] == pointer_write.preview_digest(
        {f"{NOTES_INBOX}/moved-b.md": f"{NOTES_INBOX}/Archive/moved-b.md"}, ())


def _trash(vault: Path, page: str) -> tuple[str, str]:
    """The owner trashes `page`; return where its entry and its placement sidecar now lie."""
    with principal.request_scope(principal.owner_principal(surface="cli")):
        trashed = delete_file.delete_file(vault, path=page, confirm=True)
    return trashed.trash_path, trashed.trash_meta_path


def _recover_refusal(vault: Path, who, **kwargs: Any) -> dict[str, str]:
    """The `RecoverError` that a recovery raises for `who`, as the code and reason a client is told."""
    with principal.request_scope(who):
        with pytest.raises(recover_from_trash.RecoverError) as refused:
            recover_from_trash.recover_from_trash(vault, **kwargs)
    return refused.value.as_dict()


@pytest.mark.parametrize("validate_only", [False, True])
def test_a_writer_with_no_writable_scope_cannot_recover_a_trashed_page_it_reads(confined, vault, validate_only):
    """A recovery publishes by rename, outside the batch target check: it must still be admitted as a move."""
    _, authenticate = confined
    entry, sidecar = _trash(vault, SHARED_PAGE)
    before = {path: (vault / path).read_bytes() for path in (entry, sidecar)}

    answer = _recover_refusal(vault, _writers(authenticate)["unbound-non-owner"], trash_path=entry,
                              validate_only=validate_only)

    assert answer == {"code": "WRITE_REFUSED", "reason": "target is unavailable"}
    assert {path: (vault / path).read_bytes() for path in before} == before
    assert not (vault / SHARED_PAGE).exists()


def test_a_writer_cannot_tell_a_withheld_trash_entry_from_an_absent_one(confined, vault):
    """The refusal comes from scope sets alone, so naming an entry that exists reveals nothing over naming one that does not."""
    _, authenticate = confined
    entry, _ = _trash(vault, PRIVATE)
    absent = entry.replace("private.md", "absent.md")
    assert not (vault / absent).exists()
    who = _writers(authenticate)["unbound-non-owner"]

    assert _recover_refusal(vault, who, trash_path=entry) == _recover_refusal(vault, who, trash_path=absent)


def test_a_writer_cannot_tell_a_withheld_page_outside_the_trash_from_an_absent_one(confined, vault):
    """A recovery that checks a path's existence before its confinement answers differently for a page that exists."""
    _, authenticate = confined
    who = _writers(authenticate)["unbound-non-owner"]

    assert _recover_refusal(vault, who, trash_path=PRIVATE) == _recover_refusal(
        vault, who, trash_path="Knowledge Base/Notes/absent.md")


@pytest.fixture
def inbox_by_label(unarmed, vault):
    """`confined`, with the inbox scope also selecting a project label.

    A page that carries the label has the inbox scope in the trash as it has it in the inbox, so the
    writer's scopes admit its trash entry and its inbox path alike.
    """
    (vault / "Knowledge Base/_Governance/scopes/inbox.yaml").write_text(
        f"governance_version: 1\nid: {INBOX}\nprojects: [inbox-matter]\n"
        f"paths: {json.dumps(['Capture/**', *INBOX_GLOBS])}\n", encoding="utf-8")
    authority = state_migration.assert_offline_migration_authority(source="isolated confined writer stop window")
    state_migration.arm_connector_boundary_offline(vault, authority=authority)
    return unarmed


LABELLED_PAGE = "Knowledge Base/Capture/labelled.md"
LABELLED_TEXT = "---\nproject: inbox-matter\n---\nLabelled text.\n"


def _writer_trashes_a_labelled_inbox_page(vault: Path, writer) -> Path:
    """The writer creates and deletes a page that carries the inbox label; return its trash entry."""
    created = _call(vault, writer, "manage_memory_file", operation="create", path=LABELLED_PAGE, content=LABELLED_TEXT)
    deleted = _call(vault, writer, "manage_memory_file", operation="delete", path=LABELLED_PAGE, confirm=True)
    assert "__error__" not in created and "__error__" not in deleted, (created, deleted)
    (entry,) = (vault / "Knowledge Base/_trash").rglob("*labelled.md")
    return entry


def test_a_writer_recovers_a_trashed_inbox_page_when_its_scopes_admit_the_entry_and_the_inbox(inbox_by_label, vault):
    """The admission refuses what the writer may not write and nothing else."""
    _, authenticate = inbox_by_label
    writer = authenticate("writer")
    entry = _writer_trashes_a_labelled_inbox_page(vault, writer)

    recovered = _call(vault, writer, "manage_memory_file", operation="recover",
                      trash_path=entry.relative_to(vault).as_posix())

    assert "__error__" not in recovered, recovered
    assert recovered["path"] == LABELLED_PAGE, recovered
    assert (vault / LABELLED_PAGE).read_text(encoding="utf-8") == LABELLED_TEXT
    assert not entry.exists()


def test_a_writer_cannot_recover_a_page_it_may_read_from_the_trash_to_a_path_outside_its_inbox(inbox_by_label, vault):
    """The entry is admitted, as the case above shows, so the refusal here is the restore path's: a move's
    destination is judged as a creation, and a writer may create only in its inbox."""
    _, authenticate = inbox_by_label
    writer = authenticate("writer")
    entry = _writer_trashes_a_labelled_inbox_page(vault, writer)
    entry_path = entry.relative_to(vault).as_posix()
    outside = "Knowledge Base/Notes/labelled.md"
    before = entry.read_bytes()

    answer = _call(vault, writer, "manage_memory_file", operation="recover", trash_path=entry_path, restore_path=outside)

    assert _refused(answer), answer
    assert entry.read_bytes() == before
    assert not (vault / outside).exists()


def test_an_unrestricted_caller_cannot_restore_a_protected_page_into_the_capture_folder(confined, vault):
    """A capture page keeps its path's membership for every writer, the owner included; a recovery
    restores nothing there that a batch write would refuse."""
    _, authenticate = confined
    entry, sidecar = _trash(vault, PRIVATE)
    before = {path: (vault / path).read_bytes() for path in (entry, sidecar)}
    capture = "Knowledge Base/Capture/private.md"

    answer = _call(vault, _writers(authenticate)["administration"], "manage_memory_file",
                   operation="recover", trash_path=entry, restore_path=capture)

    assert _refused(answer), answer
    assert {path: (vault / path).read_bytes() for path in before} == before
    assert not (vault / capture).exists()


@pytest.mark.parametrize("kind", ["administration", "unfenced-connector"])
def test_an_unrestricted_caller_recovers_a_governed_trashed_page_as_before(confined, vault, kind):
    """The owner is not confined: its recovery restores the page and retires the sidecar."""
    _, authenticate = confined
    original = (vault / SHARED_PAGE).read_bytes()
    entry, sidecar = _trash(vault, SHARED_PAGE)

    answer = _call(vault, _writers(authenticate)[kind], "manage_memory_file", operation="recover", trash_path=entry)

    assert answer["path"] == SHARED_PAGE, answer
    assert (vault / SHARED_PAGE).read_bytes() == original
    assert not (vault / entry).exists() and not (vault / sidecar).exists()

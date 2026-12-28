"""access: per-path tiers from _access.yaml layered over built-in defaults."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

import pytest

from evermatter import access


def _write_cfg(vault: Path, text: str) -> Path:
    p = vault / "Knowledge Base" / "_access.yaml"
    p.write_text(text, encoding="utf-8")
    return p


def test_default_tiers_without_config(vault: Path) -> None:
    assert access.access_tier(vault, "Knowledge Base/Notes/Insights/foo.md") == access.TIER_READ_WRITE
    assert access.access_tier(vault, "Knowledge Base/Sources/Articles/x.md") == access.TIER_APPEND_ONLY
    assert access.access_tier(vault, "Knowledge Base/Evidence/Legal/x.pdf") == access.TIER_APPEND_ONLY
    # No config → nothing is excluded, everything (bar excluded) is indexable.
    assert access.is_indexable(vault, "Knowledge Base/Notes/x.md") is True
    assert access.writable_reason(vault, "Knowledge Base/Notes/x.md") is None


def test_append_only_tier_is_case_insensitive() -> None:
    """On a case-insensitive filesystem (Windows/macOS) an uppercase `SOURCES/`
    aliases the real `Sources/` on disk, so the append-only guard must match
    regardless of case — else raw Sources/Evidence are editable via the alias.
    Regression for the audit's confirmed HIGH."""
    from evermatter import vault as vault_module

    for variant in ("SOURCES", "sources", "Sources", "SoUrCeS"):
        assert vault_module.in_append_only_tree(f"Knowledge Base/{variant}/Articles/x.md") is not None, variant
    for variant in ("EVIDENCE", "evidence", "Evidence"):
        assert vault_module.in_append_only_tree(f"Knowledge Base/{variant}/Legal/x.pdf") is not None, variant
    # access_tier (the batch-write backstop's source of truth) agrees.
    assert access.access_tier(Path("/vault"), "Knowledge Base/SOURCES/Articles/x.md") == access.TIER_APPEND_ONLY
    assert access.access_tier(Path("/vault"), "Knowledge Base/EVIDENCE/x.pdf") == access.TIER_APPEND_ONLY
    # A folder that merely starts with the reserved name is NOT append-only.
    assert vault_module.in_append_only_tree("Knowledge Base/Sources-of-truth/x.md") is None


def test_readonly_from_config(vault: Path) -> None:
    _write_cfg(vault, "readonly:\n  - Reference\n  - Library\n")
    assert access.access_tier(vault, "Knowledge Base/Reference/Strategy.md") == access.TIER_READONLY
    # nested + KB-stripped form both resolve to the same tier
    assert access.access_tier(vault, "Reference/sub/deep.md") == access.TIER_READONLY
    assert access.writable_reason(vault, "Knowledge Base/Reference/Strategy.md") is not None
    # readonly is still findable
    assert access.is_indexable(vault, "Knowledge Base/Reference/Strategy.md") is True
    # a non-listed folder stays read-write
    assert access.access_tier(vault, "Knowledge Base/Notes/x.md") == access.TIER_READ_WRITE


def test_excluded_hides_and_blocks(vault: Path) -> None:
    _write_cfg(vault, "excluded:\n  - Private\n")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.is_indexable(vault, "Knowledge Base/Private/secret.md") is False
    assert access.is_indexable(vault, "Knowledge Base/Notes/x.md") is True
    assert access.writable_reason(vault, "Knowledge Base/Private/secret.md") is not None


def test_a_path_is_judged_by_the_place_it_names(vault: Path) -> None:
    _write_cfg(vault, "excluded:\n  - Private\n")
    for spelled in ("Open/../Private/a.md", "./Private/a.md", "Private//a.md", "Open/./../Private/a.md"):
        assert access.access_tier(vault, f"Knowledge Base/{spelled}") == access.TIER_EXCLUDED, spelled
    assert access.access_tier(vault, "Knowledge Base/Private/../Open/a.md") == access.TIER_READ_WRITE


def test_excluded_outranks_readonly(vault: Path) -> None:
    _write_cfg(vault, "readonly:\n  - Shared\nexcluded:\n  - Shared/Private\n")
    assert access.access_tier(vault, "Shared/notes.md") == access.TIER_READONLY
    assert access.access_tier(vault, "Shared/Private/secret.md") == access.TIER_EXCLUDED


def test_config_live_reloads_on_mtime_change(vault: Path) -> None:
    p = _write_cfg(vault, "readonly:\n  - Reference\n")
    assert access.access_tier(vault, "Reference/AI.md") == access.TIER_READONLY
    future = time.time() + 2
    p.write_text("readonly: []\n", encoding="utf-8")
    os.utime(p, (future, future))
    assert access.access_tier(vault, "Reference/AI.md") == access.TIER_READ_WRITE


def test_batch_write_refuses_readonly_tree(vault: Path) -> None:
    # The central enforcement: a content write into a readonly tree is refused.
    from evermatter.vault import PlannedWrite, batch_atomic_write
    _write_cfg(vault, "readonly:\n  - Reference\n")
    blocked = vault / "Knowledge Base" / "Reference" / "x.md"
    blocked.parent.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="WRITE_REFUSED"):
        batch_atomic_write([PlannedWrite(path=blocked, content="hi")], vault_root=vault)
    # a normal path still writes fine (no-op guard for read-write tiers)
    ok = vault / "Knowledge Base" / "Notes" / "ok.md"
    ok.parent.mkdir(parents=True, exist_ok=True)
    batch_atomic_write([PlannedWrite(path=ok, content="hi")], vault_root=vault)
    assert ok.read_text(encoding="utf-8") == "hi"


def test_find_hides_excluded_tree(vault: Path) -> None:
    from evermatter import find as find_module
    secret = vault / "Knowledge Base" / "Private" / "secret.md"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("---\ntype: source\n---\nzzqqxx unique marker\n", encoding="utf-8")
    find_module.clear_cache()
    # control: surfaced when nothing excludes it
    assert any("secret" in h.path.lower() for h in find_module.find(vault, query="zzqqxx"))
    # exclude Private/ → the page disappears from results
    _write_cfg(vault, "excluded:\n  - Private\n")
    find_module.clear_cache()
    assert not any("secret" in h.path.lower() for h in find_module.find(vault, query="zzqqxx"))


def test_find_hot_cache_invalidates_when_access_policy_changes(vault: Path) -> None:
    from evermatter import find as find_module

    secret = vault / "Knowledge Base" / "Private" / "cached-secret.md"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text(
        "---\ntype: source\n---\naccess-cache-secret-marker\n",
        encoding="utf-8",
    )
    find_module.clear_cache()
    first = find_module.find(vault, query="access-cache-secret-marker")
    assert any(hit.path.endswith("cached-secret.md") for hit in first)

    _write_cfg(vault, "excluded:\n  - Private\n")

    second = find_module.find(vault, query="access-cache-secret-marker")
    assert not any(hit.path.endswith("cached-secret.md") for hit in second)


def test_publication_policy_snapshot_is_bounded_and_fails_closed(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    snapshot = access.publication_policy_snapshot(vault)
    assert snapshot is not None
    assert snapshot.fingerprint == "missing"

    config = _write_cfg(vault, "readonly: []\n")
    snapshot = access.publication_policy_snapshot(vault)
    assert snapshot is not None
    assert snapshot.fingerprint == access.policy_fingerprint(vault)

    config.write_bytes(b"x" * (access.PUBLICATION_POLICY_MAX_BYTES + 1))
    assert access.publication_policy_snapshot(vault) is None

    from evermatter import vault as vault_module

    monkeypatch.setattr(
        vault_module,
        "read_bounded_guarded_bytes",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("unreadable")),
    )
    assert access.publication_policy_snapshot(vault) is None


# --- Access-policy loading fails closed on transient errors (task 1.6) -------
#
# A transient stat/read failure on `_access.yaml` must never install a policy
# more permissive than the last good one, and must never move the access
# fingerprint that recall identity is built from.


class _Blip:
    """Toggle for a path-scoped transient filesystem error."""

    def __init__(self) -> None:
        self.active = False


def _install_blip(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    target: Path,
    error: OSError,
) -> _Blip:
    """Make `target` (and only `target`) raise `error` from `Path.<method>`."""
    blip = _Blip()
    real = getattr(Path, method)

    def fake(self: Path, *args: object, **kwargs: object) -> object:
        if blip.active and os.path.normcase(str(self)) == os.path.normcase(str(target)):
            raise error
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, fake)
    return blip


def _sharing_violation() -> OSError:
    return PermissionError(13, "The process cannot access the file")


def _bump_signature(config: Path) -> None:
    """Move the stat signature without touching content.

    The loader short-circuits on an unchanged signature, so a read-error pin
    that skips this never reaches `read_bytes` and silently tests nothing.

    A MOVED signature is also the contract under test: transient errors reuse
    the last successfully loaded policy and fingerprint regardless of whether
    the signature moved. Reuse can only hold visibility narrower or equal to
    the real policy, never wider, and convergence to the changed content
    happens at the next successful read.
    """
    stamp = config.stat().st_mtime + 10
    os.utime(config, (stamp, stamp))


def test_transient_policy_read_error_cannot_widen_visibility(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read blip must never install a policy wider than the last good one.

    Regression: `_refresh_config` stored `{"readonly": [], "excluded": []}`
    with an `unavailable:` fingerprint on OSError, so every later
    `_load_config` under the unchanged stat signature served a policy in
    which nothing was excluded — a cached fail-open on a privacy boundary.

    The signature is deliberately moved first: the contract is that a
    transient error reuses the last successfully loaded policy and fingerprint
    REGARDLESS of signature movement, converging at the next successful read.
    """
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    secret = "Knowledge Base/Private/secret.md"
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED
    good = access.policy_fingerprint(vault)

    blip = _install_blip(monkeypatch, "read_bytes", config, _sharing_violation())
    _bump_signature(config)
    blip.active = True
    during = access.policy_fingerprint(vault)
    assert during == good, "a read blip moved the access fingerprint"
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED

    blip.active = False
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED
    assert access.policy_fingerprint(vault) == good


def test_transient_policy_stat_error_cannot_widen_visibility(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stat blip must reuse the last good policy, not fall back to `missing`."""
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    secret = "Knowledge Base/Private/secret.md"
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED
    good = access.policy_fingerprint(vault)

    blip = _install_blip(monkeypatch, "stat", config, _sharing_violation())
    blip.active = True
    assert access.policy_fingerprint(vault) == good, "a stat blip moved the fingerprint"
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED


def test_unreadable_policy_without_prior_load_fails_closed(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no successful load yet, an unreadable policy excludes everything."""
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    ordinary = "Knowledge Base/Notes/ordinary.md"
    blip = _install_blip(monkeypatch, "read_bytes", config, _sharing_violation())
    blip.active = True

    assert access.access_tier(vault, ordinary) == access.TIER_EXCLUDED
    assert access.is_indexable(vault, ordinary) is False
    assert access.refuse_if_excluded(vault, ordinary) is True
    assert access.writable_reason(vault, ordinary) is not None

    blip.active = False
    assert access.access_tier(vault, ordinary) == access.TIER_READ_WRITE


def test_transient_policy_blip_does_not_flip_recall_identity(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recall identity changes only when policy content provably changed.

    A blip that flips the fingerprint makes `live_recall_checkpoint` fail
    closed and drives `recall_checkpoint` into its reprojection branch, which
    advances the recall generation with zero writes — the measured
    serve/refuse admission flap.
    """
    from evermatter import recall_policy

    config = _write_cfg(vault, "excluded:\n  - Private\n")
    before = recall_policy.recall_policy_identity(vault)

    read_blip = _install_blip(monkeypatch, "read_bytes", config, _sharing_violation())
    _bump_signature(config)
    read_blip.active = True
    assert recall_policy.recall_policy_identity(vault) == before
    read_blip.active = False

    stat_blip = _install_blip(monkeypatch, "stat", config, _sharing_violation())
    stat_blip.active = True
    assert recall_policy.recall_policy_identity(vault) == before
    stat_blip.active = False

    assert recall_policy.recall_policy_identity(vault) == before


def test_policy_vanishing_between_stat_and_read_is_transient(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file present at stat and gone at read is a race, not a deletion.

    Delete-then-write saves (editors, sync clients) briefly unlink the file.
    Treating that read-position FileNotFoundError as a settled absence both
    widened visibility AND popped the last-known-good entry, destroying the
    fallback every later transient error depends on. Only an absence observed
    at stat time is the genuine missing-policy identity.
    """
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    secret = "Knowledge Base/Private/secret.md"
    ordinary = "Knowledge Base/Notes/ordinary.md"
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED
    good = access.policy_fingerprint(vault)

    blip = _install_blip(
        monkeypatch, "read_bytes", config, FileNotFoundError(2, "No such file or directory")
    )
    _bump_signature(config)
    blip.active = True

    assert access.policy_fingerprint(vault) == good, "a read-position FNF moved the fingerprint"
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED
    # Still reusing the last known-good entry rather than failing closed proves
    # the cache survived the race: a popped entry would leave `_degraded_state`
    # with nothing and exclude every ordinary path too.
    assert access.access_tier(vault, ordinary) == access.TIER_READ_WRITE

    blip.active = False
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED
    assert access.policy_fingerprint(vault) == good


def test_policy_deleted_before_stat_becomes_the_missing_identity(vault: Path) -> None:
    """A genuine deletion, observed at stat time, is a real policy change."""
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    secret = "Knowledge Base/Private/secret.md"
    assert access.access_tier(vault, secret) == access.TIER_EXCLUDED
    assert access.policy_fingerprint(vault) != access.MISSING_POLICY_FINGERPRINT

    config.unlink()

    assert access.policy_fingerprint(vault) == access.MISSING_POLICY_FINGERPRINT
    assert access.access_tier(vault, secret) == access.TIER_READ_WRITE


_STABLE_ID_PAGE = "Knowledge Base/Notes/Insights/protected-round.md"
_STABLE_ID_SOURCE = (
    "---\ntype: insight\ntitle: Protected round\nstatus: active\n"
    "exomem_id: 22222222-2222-4222-8222-222222222222\nproject: sample-project\n---\n"
    "# Protected round\n\n## Observations\n- [planning] An earlier round.\n\n"
    "## Relations\n- relates_to [[Knowledge Base/Entities/Organizations/Sample Org.md]]\n"
)


def _stable_id_page_in_a_readonly_tree(vault: Path) -> None:
    for rel, text in (
        (_STABLE_ID_PAGE, _STABLE_ID_SOURCE),
        ("Knowledge Base/Entities/Organizations/Sample Org.md",
         "---\ntype: entity\nentity_type: organization\ntitle: Sample Org\nstatus: active\n"
         "project: sample-project\n---\n# Sample Org\n"),
    ):
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text, encoding="utf-8")
    _write_cfg(vault, "readonly:\n  - Notes/Insights\n")


def test_the_owner_is_told_why_a_page_in_a_readonly_tree_cannot_be_edited(vault: Path) -> None:
    """Defect: an edit of a page in a `readonly` tree was refused as "target is unavailable", which names neither
    the tree nor anything to change."""
    from evermatter import cli_ops, commands

    _stable_id_page_in_a_readonly_tree(vault)

    with pytest.raises(ValueError) as refused:  # the type that the writers' callers catch
        commands.op_edit_memory(vault, path=_STABLE_ID_PAGE, why="Record the round", operation={
            "kind": "replace_string", "old_string": "An earlier round.", "new_string": "The completed round.",
        })

    answer = cli_ops.error_dict(refused.value)
    assert answer["code"] == "WRITE_REFUSED"
    assert "`readonly` tree (_access.yaml)" in answer["message"]
    assert "A person can edit the page in the vault directly" in answer["remediation"]
    assert "The completed round." not in (vault / _STABLE_ID_PAGE).read_text(encoding="utf-8")


def test_a_restricted_caller_gets_the_one_opaque_refusal_for_a_write_protected_page(vault: Path) -> None:
    from evermatter import vocabulary_auxiliaries
    from evermatter.governance.principal import RequestPrincipal, request_scope

    _stable_id_page_in_a_readonly_tree(vault)
    reason = access.writable_reason(vault, _STABLE_ID_PAGE)
    assert reason is not None

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", resolved=True)):
        refusal = vocabulary_auxiliaries.protected_target_refusal(vault, _STABLE_ID_PAGE, reason)

    assert str(refusal) == "WRITE_REFUSED: target is unavailable"


# --- What the owner wrote decides, or the owner hears that it does not ------


@pytest.mark.parametrize("text", [
    "excluded:\n  - Knowledge Base/Private\n",
    "excluded:\n  - knowledge base/Private/\n",
    "excluded:\n  - 'Knowledge Base\\Private'\n",
    "excluded: Private\n",
    "excluded: Knowledge Base/Private\n",
    "excluded:\n  - Other\nexcluded:\n  - Private\n",
    "excluded:\n  - Private\nexcluded:\n  - Other\n",
])
def test_each_way_to_write_a_folder_hides_it(vault: Path, text: str) -> None:
    """Catches an entry that reads right to its author and hides nothing."""
    _write_cfg(vault, text)
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE
    assert access.unread_rules(vault) is None


@pytest.mark.parametrize("name", ["private", "PRIVATE/Inner", "Private/inner", "loose/shut.md"])
def test_an_entry_in_another_letter_case_is_reported(vault: Path, name: str) -> None:
    """Catches an entry that closes nothing without a word. The report names no folder, because each reply carries it."""
    for folder in ("Knowledge Base/Private/Inner", "Loose"):
        (vault / folder).mkdir(parents=True, exist_ok=True)
    (vault / "Loose/shut.md").write_text("Shut.", encoding="utf-8")
    config = _write_cfg(vault, f"readonly:\n  - Notes\nexcluded:\n  - Nowhere\n  - {name}\n")
    warning = access.unread_rules(vault)
    assert warning and "Entry 2 under `excluded:`" in warning and "capital letters" in warning
    assert not [part for part in name.split("/") if part in warning]
    right = {"private": "Private", "loose/shut.md": "Loose/shut.md"}.get(name, "Private/Inner")
    config.write_text(f"excluded:\n  - Nowhere\n  - {right}\n", encoding="utf-8")
    assert access.unread_rules(vault) is None


def test_a_copy_in_the_trash_keeps_the_tier_of_its_place_in_each_question_about_writes(vault: Path) -> None:
    """Catches a question about many paths that answers otherwise than the question about one of them."""
    copy = "Knowledge Base/_trash/2026-01-01/shut.md"
    (vault / copy).parent.mkdir(parents=True)
    (vault / copy).write_text("Shut.", encoding="utf-8")
    (vault / f"{copy}.meta.json").write_text(json.dumps({"original_path": "Knowledge Base/Private/shut.md"}), encoding="utf-8")
    assert access.writable_reason_among(vault, (copy,)) is None
    _write_cfg(vault, "excluded:\n  - Private\n")
    assert access.writable_reason(vault, copy) is not None
    assert access.writable_reason_among(vault, ("Knowledge Base/Notes/open.md", copy)) == access.writable_reason(vault, copy)


def test_a_report_loses_each_entry_that_names_a_closed_file_and_nothing_else(vault: Path) -> None:
    closed, opened = "Knowledge Base/Private/a.md", "Knowledge Base/Notes/b.md"
    report = {"pages": [closed, opened], "links": [{"from": opened, "to": closed}, {"from": opened, "to": opened}],
              closed: 1, "copied": closed, "kept": {"deep": [[opened, closed]]}, "count": 2}
    _write_cfg(vault, "readonly: []\nexcluded: []\n")
    assert access.without_excluded(vault, report) is report and not access.names_excluded(vault, report)
    _write_cfg(vault, "excluded:\n  - Private\n")
    assert access.without_excluded(vault, report) == {
        "pages": [opened], "links": [{"from": opened, "to": opened}], "kept": {"deep": [[opened]]}, "count": 2}
    assert access.names_excluded(vault, report["kept"]) and not access.names_excluded(vault, {"a": [opened, "Private"]})


def test_a_stored_row_that_names_a_closed_file_is_left_out(vault: Path) -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE edges (source TEXT, target TEXT)")
    conn.executemany("INSERT INTO edges VALUES (?, ?)", [("Notes/a.md", "Private/b.md"), ("Private/b.md", None), ("Notes/a.md", None)])
    _write_cfg(vault, "excluded: []\n")
    assert access.open_rows(conn, vault, "source", "target") == ""  # Such a vault pays nothing.
    _write_cfg(vault, "excluded:\n  - Private\n")
    kept = conn.execute(f"SELECT source, target FROM edges WHERE {access.open_rows(conn, vault, 'source', 'target')}").fetchall()
    assert kept == [("Notes/a.md", None)]


@pytest.mark.parametrize("name", ["No", "2024", "2024-01-02", "1.10", "010", "~x"])
def test_a_folder_name_that_yaml_reads_as_another_type_stays_its_text(vault: Path, name: str) -> None:
    """Catches a folder called `No` or `1.10` that YAML turns into False or 1.1, so that no page matches it."""
    _write_cfg(vault, f"excluded:\n  - {name}\n")
    assert access.access_tier(vault, f"Knowledge Base/{name}/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE


@pytest.mark.parametrize("text", ["", "# nothing yet\n", "excluded:\n", "excluded: []\nreadonly: ~\n", "{}\n"])
def test_an_empty_tier_is_no_rule_and_no_fault(vault: Path, text: str) -> None:
    _write_cfg(vault, text)
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_READ_WRITE
    assert access.unread_rules(vault) is None


#: Text, and the folders that it still closes when no good rules are kept.
FAULTY = {
    "bad YAML": ("excluded: [\n", ()),
    "a list, not a mapping": ("- Private\n", ()),
    "plain text": ("Private\n", ()),
    "a misspelt tier": ("exclude:\n  - Private\n", ()),
    "a misspelt tier beside a good one": ("exclude:\n  - Other\nexcluded:\n  - Private\n", ("Private",)),
    "a list inside a list": ("excluded:\n  - Private\n  - [Other]\n", ("Private",)),
    "a tree": ("excluded:\n  Private: [Diary]\n", ("Private",)),
    "a comment in place of a name": ("excluded:\n  - Private\n  - #Inbox\n", ("Private",)),
    "forgotten dashes": ("excluded:\n  Private\n  Other\n", ()),
    "commas in place of a list": ("excluded: Private, Other\n", ()),
    "a tag": ("excluded:\n  - Private\n  - !Inbox\n", ("Private",)),
    "a star": ("excluded:\n  - Private/*\n", ()),
    "the whole managed folder": ("excluded:\n  - Knowledge Base\n", ()),
    "a label in front of the name": ("excluded:\n  - path: Private\n", ("Private",)),
    "no space after the dash": ("excluded:\n  -Private\n", ()),
    "a fault in the other tier": ("readonly:\n  - [Other]\nexcluded:\n  - Private\n", ("Private",)),
    "a tag for a truth value": ("excluded:\n  - !!bool Private\n", ("Private",)),
    "a tag for a time": ("excluded:\n  - !!timestamp Private\n", ("Private",)),
    "a tag for nothing": ("excluded:\n  - !!null Private\n", ("Private",)),
    "a tag in place of a list": ("excluded: !!null Private\n", ("Private",)),
    "a tagged list behind a name": ("excluded:\n  Private: !!bool [Diary]\n", ("Private",)),
    "half a character": ('excluded:\n  - Private\n  - "\\ud800"\n', ("Private",)),
    "lists far inside each other": (f"excluded: {'[' * 2000}Private{']' * 2000}\n", ()),
}


@pytest.mark.parametrize("text", [
    "excluded:\n  Private:\n  Health:\n", "excluded:\n  - Private: true\n  - Health\n", "excluded:\n  - ./Private\n",
    "excluded: !!null [Private]\n", "!!null {excluded: [Private]}\n",
])
def test_names_with_a_colon_or_a_dot_in_front_count_like_a_list(vault: Path, text: str) -> None:
    """Catches an upgrade that opens a folder that an earlier release hid."""
    _write_cfg(vault, text)
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.unread_rules(vault) is None


def test_a_name_that_is_no_real_date_fails_no_call(vault: Path) -> None:
    """Catches a folder name that YAML tries to turn into a date and cannot."""
    _write_cfg(vault, "excluded:\n  - 2024-31-12\n")
    assert access.access_tier(vault, "Knowledge Base/2024-31-12/secret.md") == access.TIER_EXCLUDED


def test_a_name_that_is_a_number_too_long_to_print_fails_no_call(vault: Path) -> None:
    """Catches a folder name that YAML turns into a number that Python does not turn back into text."""
    name = f"0x{'F' * 5000}"
    _write_cfg(vault, f"excluded:\n  - {name}\n  - Private\n")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, f"Knowledge Base/{name}/secret.md") == access.TIER_EXCLUDED
    assert access.unread_rules(vault) is None


@pytest.mark.parametrize("text", [text for text, _closed in FAULTY.values()], ids=FAULTY)
def test_a_fault_never_opens_a_folder_that_was_closed(vault: Path, text: str) -> None:
    """Catches a slip while editing the file that opens every private folder at once."""
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED

    config.write_text(text, encoding="utf-8")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE
    fingerprint = access.policy_fingerprint(vault)
    assert access.publication_policy_snapshot(vault).fingerprint == fingerprint
    state = access.bounded_policy_state(vault)
    assert state[0] == fingerprint and "Private" in state[1]["excluded"]
    assert "in force before" in access.unread_rules(vault)

    config.write_text("excluded:\n  - Other\n", encoding="utf-8")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_READ_WRITE
    assert access.unread_rules(vault) is None


def test_a_new_entry_beside_a_fault_closes_its_folder_at_once(vault: Path) -> None:
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    before = access.policy_fingerprint(vault)
    config.write_text("excluded:\n  - Health\n  - [Other]\n", encoding="utf-8")
    for folder in ("Private", "Health"):
        assert access.access_tier(vault, f"Knowledge Base/{folder}/secret.md") == access.TIER_EXCLUDED, folder
    assert access.policy_fingerprint(vault) != before


def test_a_restart_beside_a_broken_file_keeps_the_last_rules(vault: Path) -> None:
    """Catches a service that restarts while the file is broken and opens the folders that were hidden before."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    good = access.policy_fingerprint(vault)
    config.write_text("excluded: [\n", encoding="utf-8")
    _restart()

    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE
    assert access.policy_fingerprint(vault) == access.publication_policy_snapshot(vault).fingerprint == good
    assert "in force before" in access.unread_rules(vault)


def test_a_restart_keeps_the_rules_beside_half_a_character(vault: Path) -> None:
    """Catches rules that are in force and that the next process does not learn."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, 'excluded:\n  - Private\n  - "\\ud800"\n')
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    config.write_text("excluded: [\n", encoding="utf-8")
    _restart()

    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED


@pytest.mark.parametrize("folder", ["Notes/Cafe\u0301", "Notes/\uff23afe"])
def test_rules_that_an_earlier_release_kept_still_close_their_folder(vault: Path, folder: str) -> None:
    """An earlier release kept each name as it was typed. The file is broken when the new release first starts."""
    from evermatter import state_paths

    state = state_paths.ensure_vault_state_dir(vault)
    kept = {"fingerprint": "earlier", "readonly": [], "excluded": [folder]}
    (state / access.KEPT_RULES_FILENAME).write_text(json.dumps(kept), encoding="utf-8")
    _write_cfg(vault, "excluded: [\n")
    _restart()

    assert access.access_tier(vault, f"Knowledge Base/{folder}/page.md") == access.TIER_EXCLUDED



@pytest.mark.parametrize(("text", "closed"), FAULTY.values(), ids=FAULTY)
def test_a_first_file_with_a_fault_closes_what_it_can_and_says_so(vault: Path, text: str, closed: tuple[str, ...]) -> None:
    """Catches a first slip that hides nothing without a word, or that shuts the owner out of every page."""
    _write_cfg(vault, text)
    tier = access.TIER_EXCLUDED if closed else access.TIER_READ_WRITE
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == tier
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE
    warning = access.unread_rules(vault)
    assert "may be open" in warning
    assert not any(name in warning for name in ("Private", "Other", "Inbox", "Diary"))


def test_a_deep_value_beside_the_entries_leaves_their_folders_closed(vault: Path) -> None:
    """Catches a refusal of the whole file, which would open the folder that an entry beside the value closes."""
    _write_cfg(vault, "excluded:\n  - Notes/Secret\nzz: " + "[" * 100 + "]" * 100 + "\n")

    assert access.access_tier(vault, "Knowledge Base/Notes/Secret/page.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE


def _restart() -> None:
    access._CACHE.clear()  # what a new process starts with
    access._UNOPENED.clear()


@pytest.mark.parametrize("restart", [False, True], ids=["same process", "restart"])
@pytest.mark.parametrize("next_slip", ["version: 1\nexcluded: [Private\n", None], ids=["bad YAML", "cannot be opened"])
def test_rules_beside_a_fault_outlast_the_next_slip(
    vault: Path, monkeypatch: pytest.MonkeyPatch, next_slip: str | None, restart: bool
) -> None:
    """Catches a fallback that remembers only a file without any fault, and so opens what a faulty file closed."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "version: 1\nexcluded: [Private]\n")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    if restart:
        _restart()
    if next_slip is None:
        _install_blip(monkeypatch, "read_bytes", config, _sharing_violation()).active = True
        config.write_text("version: 2\nexcluded: [Private]\n", encoding="utf-8")
    else:
        config.write_text(next_slip, encoding="utf-8")

    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE
    assert "in force" in access.unread_rules(vault)


def test_a_process_that_missed_a_slip_takes_its_rules_from_the_one_that_saw_it(vault: Path) -> None:
    """Catches a second process of the vault that writes its older rules over the wider ones, and opens a folder."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "excluded: [Other]\n")
    access.policy_fingerprint(vault)
    second = dict(access._CACHE)
    config.write_text("version: 1\nexcluded: [Private]\n", encoding="utf-8")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED

    access._CACHE.clear()
    access._CACHE.update(second)  # the other process, which has not read the file since
    config.write_text("excluded: [\n", encoding="utf-8")
    for folder in ("Private", "Other"):
        assert access.access_tier(vault, f"Knowledge Base/{folder}/secret.md") == access.TIER_EXCLUDED, folder
    assert access.publication_policy_snapshot(vault).fingerprint == access.policy_fingerprint(vault)
    _restart()
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED


def _as_process(cache: dict[str, access._Rules]) -> None:
    """Go on as another process of the vault, which holds the rules that it read last."""
    access._CACHE.clear()
    access._CACHE.update(cache)
    access._UNOPENED.clear()


def _saved(config: Path, text: str) -> None:
    config.write_text(text, encoding="utf-8")
    _bump_signature(config)


def test_the_same_broken_bytes_saved_again_open_no_folder(vault: Path) -> None:
    """Catches a process that knows the broken bytes, writes its own rules over the wider kept ones, and opens a folder."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    broken, health = "excluded: [\n", "Knowledge Base/Health/secret.md"
    config = _write_cfg(vault, "excluded: [Private]\n")
    access.policy_fingerprint(vault)
    _saved(config, broken)
    access.policy_fingerprint(vault)
    first = dict(access._CACHE)

    _as_process({})
    _saved(config, "excluded: [Private, Health]\n")
    assert access.access_tier(vault, health) == access.TIER_EXCLUDED
    _saved(config, broken)
    assert access.access_tier(vault, health) == access.TIER_EXCLUDED

    _as_process(first)
    assert "Health" in access.bounded_policy_state(vault)[1]["excluded"]
    assert access.access_tier(vault, health) == access.TIER_EXCLUDED
    _restart()
    assert access.access_tier(vault, health) == access.TIER_EXCLUDED


def test_one_request_keeps_its_rules_when_another_process_keeps_wider_ones(vault: Path) -> None:
    """Catches a bounded check that disagrees with the live identity, so that no index is published beside a fault."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    _write_cfg(vault, "version: 1\nexcluded: [Private]\n")
    access.policy_fingerprint(vault)
    live = access.bounded_policy_state(vault)
    kept = state_paths.vault_state_dir(vault) / access.KEPT_RULES_FILENAME
    with access.bind_bounded_policy(vault, live):
        kept.write_text('{"fingerprint": "wider", "excluded": ["Health", "Private"], "readonly": []}\n', encoding="utf-8")
        assert access.policy_fingerprint(vault) == live[0]

    assert access.publication_policy_snapshot(vault).fingerprint == access.policy_fingerprint(vault) != live[0]


@pytest.mark.parametrize("state_folder", [False, True])
def test_two_processes_with_the_same_rules_beside_a_fault_hold_one_identity(vault: Path, state_folder: bool) -> None:
    """Catches indexes that two processes of one vault rebuild in turn, because each names the same rules its own way."""
    from evermatter import state_paths

    if state_folder:
        state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "")
    identities = {}
    for order in ("Private, Health", "Health, Private", "Health"):
        _as_process({})
        _saved(config, f"excluded: [{order}]\n")
        access.policy_fingerprint(vault)
        identities[order] = dict(access._CACHE)
    _saved(config, "version: 1\nexcluded: [Other, Private]\n")
    for order, cache in identities.items():
        _as_process(cache)
        assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
        identities[order] = access.policy_fingerprint(vault)

    assert len(set(identities.values())) == 1, identities


def test_the_order_of_the_entries_beside_a_fault_moves_no_identity_of_the_file(vault: Path) -> None:
    """Catches an upgrade that rebuilds the indexes of a file with an unknown key, which the last release read as whole."""
    import hashlib

    config = _write_cfg(vault, "version: 1\nexcluded: [Private, Health]\n")
    assert access.policy_fingerprint(vault) == hashlib.sha256(config.read_bytes()).hexdigest()


def test_a_file_that_cannot_be_opened_closes_what_another_process_read(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a process that missed the last good file and shows a folder that the file hides."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "excluded: [Private]\n")
    access.policy_fingerprint(vault)
    first = dict(access._CACHE)
    _as_process({})
    _saved(config, "excluded: [Private, Health]\n")
    good = access.policy_fingerprint(vault)

    _as_process(first)
    _install_blip(monkeypatch, "read_bytes", config, _sharing_violation()).active = True
    assert access.access_tier(vault, "Knowledge Base/Health/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE
    assert access.policy_fingerprint(vault) == good


def test_rules_that_another_process_kept_count_as_known(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a process whose first file was broken and that goes on as if the vault had no rules."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "excluded: [\n")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_READ_WRITE
    assert access.bounded_policy_state(vault) is None
    first = dict(access._CACHE)

    _as_process({})
    _saved(config, "excluded: [Private]\n")
    access.policy_fingerprint(vault)

    _as_process(first)
    _saved(config, "excluded: [ \n")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    state = access.bounded_policy_state(vault)
    assert state is not None and state[1]["excluded"] == ["Private"]

    _as_process(first)
    _install_blip(monkeypatch, "read_bytes", config, _sharing_violation()).active = True
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_READ_WRITE


@pytest.mark.skipif(os.name == "nt", reason="a link needs a privilege there")
def test_a_link_to_a_missing_file_is_a_file_that_cannot_be_opened(vault: Path) -> None:
    from evermatter import read_engine_client
    from evermatter.relayout import disclosure

    assert read_engine_client._access_frame(vault)["harmless"] is None
    (vault / "Knowledge Base" / "_access.yaml").symlink_to(vault / "gone.yaml")
    assert access.access_tier(vault, "Knowledge Base/Notes/open.md") == access.TIER_EXCLUDED
    assert "cannot be opened" in access.unread_rules(vault)
    # To the Rust engine a missing file is None, so a None here would let it serve a page that Python hides.
    assert read_engine_client._access_frame(vault)["harmless"] is not None
    assert disclosure._load_access(vault)[0] == disclosure.STATE_UNKNOWN


def test_the_engine_answers_no_query_of_records_while_the_owner_is_owed_a_warning(vault: Path) -> None:
    """Catches a reply of the Rust engine without the warning, also when the fault comes while the engine reads."""
    from evermatter import read_engine_client
    from evermatter.governance.principal import owner_principal, request_scope

    config = _write_cfg(vault, "readonly:\n  - Notes\n")
    with request_scope(owner_principal(surface="mcp")):
        assert read_engine_client._released_whole(vault)
        before = access.policy_fingerprint(vault), read_engine_client.governance_digest(vault)
        config.write_text("readonly:\n  - Notes\nmine: 1\n", encoding="utf-8")
        assert not read_engine_client._released_whole(vault)
        assert access.policy_fingerprint(vault) == before[0], "the rules in force are the same"
        assert read_engine_client.governance_digest(vault) != before[1]


@pytest.mark.parametrize("missed", ["an exclusion", "all earlier rules"])
def test_no_row_is_released_by_rules_that_only_this_process_remembers(vault: Path, missed: str) -> None:
    """Catches the read door, which releases rows by the rules that it knew itself, while the worker closed a folder."""
    from evermatter import read_engine_client, state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "readonly: [Other]\n")
    assert read_engine_client._released_whole(vault)
    door = dict(access._CACHE)
    config.write_text("version: 1\nexcluded: [Private]\n", encoding="utf-8")
    assert not read_engine_client._released_whole(vault)

    config.write_text("excluded: [\n", encoding="utf-8")
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    # Another process of the vault, whose own rules hide nothing. What the worker kept for it may be lost.
    (state_paths.vault_state_dir(vault) / access.KEPT_RULES_FILENAME).unlink()
    access._CACHE.clear()
    if missed == "an exclusion":
        access._CACHE.update(door)
    assert not read_engine_client._released_whole(vault)


def test_a_fault_in_the_access_file_stops_no_upgrade(vault: Path) -> None:
    """Catches a doctor row that fails the preflight of an upgrade, which has stopped the service by then."""
    from evermatter import doctor

    _write_cfg(vault, "version: 1\nexcluded: [Private]\n")
    (check,) = doctor._check_access_file(vault)
    assert check.status == "fail" and not check.blocks_start


def test_the_owner_hears_that_the_file_cannot_be_opened(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    blip = _install_blip(monkeypatch, "read_bytes", config, _sharing_violation())
    blip.active = True
    assert "Every page stays hidden" in access.unread_rules(vault)
    blip.active = False
    assert access.unread_rules(vault) is None


def test_each_reply_to_the_owner_says_that_the_file_cannot_be_used(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a broken file that only the log knows about. The fault names a line and quotes nothing of the file."""
    from test_disk_warning_notice import owner_reply

    calls = (("read_instructions", {}), ("recall_context", {"turn": "anything"}), ("search_memory", {"query": "anything"}))
    config = _write_cfg(vault, "excluded:\n  - Private\n")
    for name, arguments in calls:
        reply = owner_reply(monkeypatch, name, arguments)
        assert "access_warning" not in reply.get("result", reply), name
    config.write_text("excluded:\n  - [Private]\n", encoding="utf-8")
    for name, arguments in calls:
        reply = owner_reply(monkeypatch, name, arguments)
        warning = reply.get("result", reply)["access_warning"]  # a search reply stands in a field of its own
        assert "line 2" in warning and "Private" not in warning, name


def test_another_caller_hears_nothing_about_the_owners_rules(vault: Path) -> None:
    from types import SimpleNamespace

    from evermatter.command_surface import with_access_warning

    _write_cfg(vault, "excluded: [\n")
    assert with_access_warning({"rows": []}, SimpleNamespace(audience_id="app:guest"), vault) == {"rows": []}


def test_a_refusal_and_a_rest_reply_carry_the_warning_too(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches the two routes beside the plain result: the hook reads recall over REST, and a hidden page refuses."""
    from starlette.testclient import TestClient
    from test_disk_warning_notice import owner_reply

    from evermatter import server

    _write_cfg(vault, "exclude:\n  - Private\n")
    refused = owner_reply(monkeypatch, "read_page", {"page": "no such page"})
    assert "error" in refused and "access_warning" in refused
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "test-key")
    with TestClient(server.build_server(require_auth=False).http_app(), base_url="http://127.0.0.1:8765") as client:
        reply = client.post(
            "/api/recall_context", json={"turn": "anything"}, headers={"Authorization": "Bearer test-key"}).json()
    assert "access_warning" in reply["data"], reply


def test_the_same_bytes_that_now_hide_more_get_a_new_identity(vault: Path) -> None:
    """Catches an index that was built while the entry hid nothing and still counts as current."""
    import hashlib

    plain = _write_cfg(vault, "excluded:\n  - Private\n")
    assert access.policy_fingerprint(vault) == hashlib.sha256(plain.read_bytes()).hexdigest()
    wrapped = _write_cfg(vault, "excluded:\n  - Knowledge Base/Private\n")
    fingerprint = access.policy_fingerprint(vault)
    assert fingerprint != hashlib.sha256(wrapped.read_bytes()).hexdigest()
    assert access.publication_policy_snapshot(vault).fingerprint == fingerprint
    assert access.bounded_policy_state(vault)[0] == fingerprint
    # A name outside ASCII matched one spelling of a file, and matches each now.
    wrapped.write_text("excluded:\n  - Notes/caf\u00e9.md\n", encoding="utf-8")
    assert access.policy_fingerprint(vault) != hashlib.sha256(wrapped.read_bytes()).hexdigest()


def test_a_folder_that_only_the_read_door_saw_close_stays_closed(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches rules that only the door read, lost to the worker and to the next door once the file breaks."""
    from evermatter import read_door, state_paths

    state_paths.ensure_vault_state_dir(vault)
    health = "Knowledge Base/Health/secret.md"
    config = _write_cfg(vault, "excluded: [Private]\n")
    access.policy_fingerprint(vault)
    worker = dict(access._CACHE)

    _as_process({})
    with monkeypatch.context() as door:
        door.setattr(read_door, "in_door", lambda: True)
        _saved(config, "excluded: [Private, Health]\n")
        assert access.access_tier(vault, health) == access.TIER_EXCLUDED

    _saved(config, "excluded: [Private, Health\n")
    _as_process(worker)
    assert access.access_tier(vault, health) == access.TIER_EXCLUDED
    _as_process({})
    assert access.access_tier(vault, health) == access.TIER_EXCLUDED


def test_a_slow_process_puts_no_older_rules_back(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a process that read the file before it grew and stores its rules after another process stored the new ones."""
    from evermatter import durable_write, state_paths

    state_paths.ensure_vault_state_dir(vault)
    health = "Knowledge Base/Health/secret.md"
    config = _write_cfg(vault, "excluded: [Private]\n")
    store = durable_write.replace_text

    def slowly(*args, **kwargs) -> None:  # noqa: ANN002, ANN003
        monkeypatch.setattr(durable_write, "replace_text", store)
        slow = dict(access._CACHE)
        _as_process({})
        _saved(config, "excluded: [Private, Health]\n")
        access.policy_fingerprint(vault)
        _as_process(slow)
        store(*args, **kwargs)

    monkeypatch.setattr(durable_write, "replace_text", slowly)
    access.policy_fingerprint(vault)

    _saved(config, "excluded: [Private, Health\n")
    _as_process({})
    assert access.access_tier(vault, health) == access.TIER_EXCLUDED


@pytest.mark.parametrize("slip", ["excluded: [\n", None], ids=["the file has a fault", "the file cannot be opened"])
def test_processes_that_remember_different_folders_close_all_of_them(
    vault: Path, monkeypatch: pytest.MonkeyPatch, slip: str | None
) -> None:
    """Catches a process that keeps its first decision about a broken file while another one closes more folders."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "")
    caches: dict[str, dict[str, access._Rules]] = {}
    for folder in ("Private", "Health"):
        _as_process({})
        _saved(config, f"excluded: [{folder}]\n")
        access.policy_fingerprint(vault)
        caches[folder] = dict(access._CACHE)
    if slip is None:
        _install_blip(monkeypatch, "read_bytes", config, _sharing_violation()).active = True
        _bump_signature(config)
    else:
        _saved(config, slip)

    identities = {}
    for folder in ("Health", "Private", "Health"):  # The first one decides again after the other one was heard.
        _as_process(caches[folder])
        identities[folder] = access.policy_fingerprint(vault), tuple(access.unbounded_policy_state(vault)[1]["excluded"])
        caches[folder] = dict(access._CACHE)
    _as_process({})
    identities["restart"] = access.policy_fingerprint(vault), tuple(access.unbounded_policy_state(vault)[1]["excluded"])

    assert len({fingerprint for fingerprint, _paths in identities.values()}) == 1, identities
    assert all(sorted(paths) == ["Health", "Private"] for _fingerprint, paths in identities.values()), identities


def test_two_processes_that_store_at_once_lose_no_folder(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a process that writes its folders over those that another process stored after it read the copy."""
    from evermatter import durable_write, state_paths

    state_paths.ensure_vault_state_dir(vault)
    config = _write_cfg(vault, "")
    caches = []
    for folder in ("Private", "Health", "Other"):
        _as_process({})
        _saved(config, f"excluded: [{folder}]\n")
        access.policy_fingerprint(vault)
        caches.append(dict(access._CACHE))
    _saved(config, "excluded: [\n")
    store = durable_write.replace_text

    def slowly(*args, **kwargs) -> None:  # noqa: ANN002, ANN003
        monkeypatch.setattr(durable_write, "replace_text", store)
        slow = dict(access._CACHE)
        _as_process(caches[1])
        access.policy_fingerprint(vault)
        _as_process(slow)
        store(*args, **kwargs)

    monkeypatch.setattr(durable_write, "replace_text", slowly)
    _as_process(caches[0])
    access.policy_fingerprint(vault)

    _as_process({})
    assert access.access_tier(vault, "Knowledge Base/Health/secret.md") == access.TIER_EXCLUDED


def test_a_file_without_a_fault_asks_for_no_shared_copy(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a look at the shared copy on each page that is judged under rules that were read well."""
    from evermatter import state_paths

    state_paths.ensure_vault_state_dir(vault)
    _write_cfg(vault, "excluded: [Private]\n")
    access.policy_fingerprint(vault)
    asked = []
    monkeypatch.setattr(state_paths, "vault_state_dir", lambda root: asked.append(root) or root)
    assert access.access_tier(vault, "Knowledge Base/Private/secret.md") == access.TIER_EXCLUDED
    assert not asked

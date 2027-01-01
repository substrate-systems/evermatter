"""The owner finds out which skills are broken and which a status switched off, and a write says when it leaves a page that is no skill."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F401, F811

from __future__ import annotations

import dataclasses
import datetime as dt
import json
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_context_catalogue import _write
from test_governance_egress import _external
from test_skill_block import CHECK, MEETING, _skill_page
from test_skills_context import ALPHA, KB, _activate, _names, _refresh, skills_vault
from test_skills_extension import _cap_below_full

from evermatter import audit as audit_module
from evermatter import (
    claude_skill_limits,
    create_file,
    reserved_paths,
    set_frontmatter_field,
    skill_files,
    skill_findings,
    skill_serving,
    skills_extension,
    vault,
    vault_skills,
)
from evermatter.governance import principal

BAD = f"{KB}/Skills/bad/SKILL.md"


def _findings(root: Path) -> list[audit_module.AuditFinding]:
    report = audit_module.audit(root, categories=[skill_findings.CATEGORY])
    return [finding for finding in report.findings if finding.category == skill_findings.CATEGORY]


def _of(root: Path, kind: str) -> list[audit_module.AuditFinding]:
    return [finding for finding in _findings(root) if (finding.meta or {}).get("class") == kind]


def test_a_link_to_a_skill_page_that_does_not_exist_is_reported_and_the_catalogue_still_lists_the_skill(skills_vault):
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[Skills/check-earlier-notes/SKILL]].\n")
    _refresh(skills_vault)

    (found,) = _of(skills_vault, skill_findings.BROKEN_LINK)

    assert found.path == MEETING
    assert (found.meta["target"], found.meta["cause"]) == ("Skills/check-earlier-notes/SKILL", "missing")
    assert "meeting" in _names(_activate(skills_vault)["skills"])


def test_a_link_to_a_skill_that_is_switched_off_is_reported(skills_vault):
    _skill_page(skills_vault, CHECK, "check-earlier-notes", status="archived")
    _skill_page(skills_vault, MEETING, "meeting", "1. Run [[Skills/check-earlier-notes/SKILL]].\n")
    _refresh(skills_vault)

    (found,) = _of(skills_vault, skill_findings.BROKEN_LINK)

    assert (found.path, found.meta["cause"]) == (MEETING, "switched_off")


def test_a_link_to_a_live_skill_and_a_bare_title_that_names_nothing_are_not_reported(skills_vault):
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(
        skills_vault, MEETING, "meeting",
        "1. Run [[Skills/check-earlier-notes/SKILL]] and [[SKILL]]; see [[Skills/gone/notes]] and [[a title nobody wrote]].\n",
    )
    _refresh(skills_vault)

    assert _of(skills_vault, skill_findings.BROKEN_LINK) == []


def test_two_live_skills_with_one_name_are_one_finding_and_a_switched_off_twin_is_not_counted(skills_vault):
    _skill_page(skills_vault, CHECK, "twin")
    _skill_page(skills_vault, MEETING, "twin")
    _skill_page(skills_vault, f"{KB}/Skills/old-twin/SKILL.md", "twin", status="superseded")
    _refresh(skills_vault)

    (found,) = _of(skills_vault, skill_findings.DUPLICATE_NAME)

    assert found.paths == sorted([CHECK, MEETING])
    assert found.meta["count"] == 2


def test_a_skill_named_outside_the_agent_skills_format_is_reported_and_the_catalogue_still_lists_it(skills_vault):
    _skill_page(skills_vault, CHECK, "Plan A Trip")
    _skill_page(skills_vault, MEETING, "plan-a-trip")
    _refresh(skills_vault)

    (found,) = _of(skills_vault, skill_findings.INVALID_NAME)

    assert (found.path, found.meta["name"]) == (CHECK, "Plan A Trip")
    assert "Plan A Trip" in _names(_activate(skills_vault)["skills"])


def test_a_description_past_the_format_length_is_reported_and_one_at_the_length_is_not(skills_vault):
    """Recall cuts the description at the format's length, so the words that say when the skill fits can be lost."""
    _write(skills_vault, CHECK, "---\nname: check-earlier-notes\ndescription: " + "x" * 1025 + "\n---\n\n# Check\n")
    _write(skills_vault, MEETING, "---\nname: meeting\ndescription: " + "y" * 1024 + "\n---\n\n# Meeting\n")
    _refresh(skills_vault)

    (found,) = _of(skills_vault, skill_findings.LONG_DESCRIPTION)

    assert (found.path, found.meta["chars"]) == (CHECK, 1025)


def test_a_skill_page_whose_body_passes_the_authoring_limit_is_reported_and_its_frontmatter_does_not_count(skills_vault):
    """An agent reads the whole page on each use, so the owner learns when its sections belong in files."""
    limit = claude_skill_limits.load().core_body_lines
    _write(skills_vault, CHECK, "---\nname: check-earlier-notes\ndescription: Use it.\n---\n\n" + "step\n" * (limit + 1))
    # A long frontmatter with a body at the limit: the guidance counts the body only.
    padding = "".join(f"field{number}: x\n" for number in range(40))
    _write(skills_vault, MEETING, "---\nname: meeting\ndescription: Use it.\n" + padding + "---\n" + "step\n" * limit)
    _refresh(skills_vault)

    (found,) = _of(skills_vault, skill_findings.LONG_CORE)

    assert (found.path, found.severity, found.meta["limit"]) == (CHECK, "warn", limit)
    assert found.meta["lines"] > limit


def test_a_skill_folder_past_the_extension_limits_is_reported(skills_vault, monkeypatch):
    """The extension hands such a skill over without some of its files, so the owner learns why they are missing there."""
    monkeypatch.setattr(skill_files, "SERVED_MAX_FILES", 3)
    _skill_page(skills_vault, CHECK, "check-earlier-notes")
    _skill_page(skills_vault, MEETING, "meeting")
    for number in range(3):
        _write(skills_vault, f"{KB}/Skills/check-earlier-notes/references/extra-{number}.md", "# Extra\n")
    _refresh(skills_vault)

    (found,) = _of(skills_vault, skill_findings.LARGE_FOLDER)

    assert found.path == CHECK


def test_a_folder_over_the_limit_only_by_files_the_owner_cannot_download_is_no_finding(skills_vault, monkeypatch):
    """The audit counts what the extension serves: files capped below full disclosure are not offered, so they do
    not fill the folder either."""
    monkeypatch.setattr(skill_files, "SERVED_MAX_FILES", 3)
    _skill_page(skills_vault, MEETING, "meeting")
    for number in range(3):
        _write(skills_vault, f"{KB}/Skills/meeting/references/extra-{number}.md", "# Extra\n")
    _cap_below_full(
        skills_vault, "meeting-files", "01ARZ3NDEKTSV4RRFFQ69G5FCV", "01ARZ3NDEKTSV4RRFFQ69G5FD0",
        "Skills/meeting/references/**",
    )
    _refresh(skills_vault)

    assert _of(skills_vault, skill_findings.LARGE_FOLDER) == []


@pytest.mark.parametrize("name", ["a", "plan-a-trip", "v2-plan", "x" * 64])
def test_a_name_in_the_format_is_no_finding(name):
    assert vault_skills.name_fits_format(name)


@pytest.mark.parametrize("name", ["", "Plan", "plan a trip", "-plan", "plan-", "plan--trip", "plan_trip", "plän", "x" * 65])
def test_a_name_outside_the_format_is_a_finding(name):
    assert not vault_skills.name_fits_format(name)


def test_a_skill_page_without_its_fields_is_reported_and_a_captured_one_in_sources_is_not(skills_vault):
    found = _of(skills_vault, skill_findings.MISSING_FIELDS)

    assert [finding.path for finding in found] == [BAD]


def _report(root: Path) -> dict:
    return audit_module.audit(root, categories=[skill_findings.CATEGORY]).as_public_dict()


@pytest.mark.parametrize(
    ("switched_off", "sentence"),
    [
        (1, "1 skill is switched off by status, so no turn offers it."),
        (3, "3 skills are switched off by status, so no turn offers them."),
        (7, "7 skills are switched off by status, so no turn offers them."),
    ],
)
def test_skills_a_status_switched_off_are_information_with_their_count_and_no_work(skills_vault, switched_off, sentence):
    for number in range(switched_off):
        _skill_page(skills_vault, f"{KB}/Skills/off-{number}/SKILL.md", f"off-{number}", status="archived")
    _refresh(skills_vault)

    report = _report(skills_vault)
    info = report["metadata"][skill_findings.SWITCHED_OFF]

    assert info["count"] == switched_off
    listed = min(switched_off, skill_findings._SHOWN)
    assert info["paths"] == [f"{KB}/Skills/off-{number}/SKILL.md" for number in range(listed)]
    assert info["detail"].startswith(sentence)
    # A cut list says that it is cut.
    assert info["detail"].endswith(f"The first {listed} of {switched_off} paths are listed.") == (switched_off > listed)
    # A status is the owner's to set, so it is no finding and adds to no count of work.
    assert [finding for finding in report["findings"] if finding["path"].startswith(f"{KB}/Skills/off-")] == []
    assert report["presentation"]["actionable_count"] == len(_findings(skills_vault))


def test_a_vault_that_switched_no_skill_off_reports_no_such_information(skills_vault):
    _skill_page(skills_vault, MEETING, "meeting")
    _refresh(skills_vault)

    assert skill_findings.SWITCHED_OFF not in _report(skills_vault).get("metadata", {})


def test_a_kind_lists_its_cap_and_counts_the_rest(skills_vault, monkeypatch):
    monkeypatch.setattr(skill_findings, "PER_KIND", 2)
    for number in range(4):
        _write(skills_vault, f"{KB}/Skills/nameless-{number}/SKILL.md", "---\nname: only-a-name\n---\n\n# x\n")
    _refresh(skills_vault)

    missing = _of(skills_vault, skill_findings.MISSING_FIELDS)
    (omitted,) = _of(skills_vault, skill_findings.OMITTED)
    _findings_list, coverage, _switched_off = skill_findings.check(skills_vault)

    assert len(missing) == 2
    assert (omitted.meta["kind"], omitted.meta["omitted"]) == (skill_findings.MISSING_FIELDS, 3)
    assert coverage == "partial"


def test_a_vault_without_a_built_catalogue_says_unknown_and_never_none_found(tmp_path):
    assert skill_findings.check(tmp_path) == ([], "unknown", None)


def test_a_caller_that_is_not_the_owner_gets_no_findings(skills_vault):
    with principal.request_scope(_external()):
        assert skill_findings.check(skills_vault) == ([], "unknown", None)


def test_a_write_that_drops_a_skill_description_succeeds_and_says_the_page_is_not_a_skill(skills_vault):
    _skill_page(skills_vault, MEETING, "meeting")
    _refresh(skills_vault)

    result = set_frontmatter_field.set_frontmatter_field(
        skills_vault, path=MEETING, field="description", value="", why="Test an edit that blanks the description.",
        today=dt.date(2026, 5, 24),
    )

    assert vault_skills.NOT_A_SKILL in result.warnings
    assert vault_skills.recognise(MEETING, {"name": "meeting", "description": ""}) is None


@pytest.mark.parametrize(
    ("frontmatter", "warned"),
    [
        ({"title": "Draft", "name": "draft"}, True),
        ({"title": "Draft", "name": "draft", "description": "Use when drafting."}, False),
    ],
)
def test_a_new_skill_page_is_warned_about_only_when_it_lacks_its_fields(skills_vault, frontmatter, warned):
    result = create_file.create_file(
        skills_vault, path=f"{KB}/Skills/draft/SKILL.md", content="# Draft\n\n1. Do it.\n", frontmatter=frontmatter,
        today=dt.date(2026, 5, 24),
    )

    assert (vault_skills.NOT_A_SKILL in result.warnings) is warned


def test_an_ordinary_page_write_carries_no_skill_warning(skills_vault):
    result = create_file.create_file(
        skills_vault, path=f"{KB}/Notes/Insights/plain.md",
        content="# Plain\n\n## Observations\n\n- [constraint] Keep generated output sealed.\n",
        frontmatter={"type": "insight", "title": "Plain", "status": "active"}, today=dt.date(2026, 5, 24),
        relation_disposition="reviewed_none", relation_review_reason="A standalone test page.",
    )

    assert vault_skills.NOT_A_SKILL not in result.warnings


def _client_limits(monkeypatch, **fields) -> None:
    """Shrink the client's limits so a test file need not reach 100 KB to cross one."""
    patched = dataclasses.replace(claude_skill_limits.load(), **fields)
    monkeypatch.setattr(claude_skill_limits, "load", lambda: patched)


def _client(root: Path, limit: str) -> list[audit_module.AuditFinding]:
    return [finding for finding in _of(root, skill_findings.CLIENT_LIMIT) if finding.meta.get("limit") == limit]


def _put_file(root: Path, rel: str, data: bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_a_skill_past_a_client_limit_is_reported(skills_vault, monkeypatch):
    """A scanned connector takes at most 100 KB a text file and 400 KB a skill, sizes the extension does not set.
    A server added with `claude mcp add` is not scanned, so the finding is information, not a warning."""
    _client_limits(monkeypatch, text_file_bytes=400, skill_bytes=600)
    zeta = f"{KB}/Skills/zeta"
    _put_file(skills_vault, f"{zeta}/references/big-table.md", b"x" * 500)
    _put_file(skills_vault, f"{zeta}/references/another.md", b"y" * 50)
    _refresh(skills_vault)

    (text,) = _client(skills_vault, "text_file")
    (skill,) = _client(skills_vault, "skill_bytes")

    assert (text.path, text.severity, text.paths) == (f"{zeta}/SKILL.md", "info", ["references/big-table.md"])
    assert "Recall and read_page" in text.detail and "claude mcp add" in text.detail and text.proposed_fix
    assert (skill.path, skill.severity) == (f"{zeta}/SKILL.md", "info")


def test_a_binary_a_scanned_connector_refuses_is_reported(skills_vault):
    """An archive or another binary, such as WebP, keeps a scanned skill from loading; a text file under a
    folder such as dist/ does the same."""
    _put_file(skills_vault, f"{KB}/Skills/zeta/bundle.zip", b"PK\x03\x04" + bytes(range(256)))
    _put_file(skills_vault, ALPHA.replace("SKILL.md", "dist/built.md"), b"# Built\n")
    _refresh(skills_vault)

    refused = _client(skills_vault, "unsupported_file")
    (zeta,) = [f for f in refused if f.path.endswith("/zeta/SKILL.md")]
    (alpha,) = [f for f in refused if f.path == ALPHA]

    assert zeta.paths == ["bundle.zip"]
    assert alpha.paths == ["dist/built.md"]


def test_a_skill_whose_own_folder_sits_under_a_dist_folder_is_not_refused(skills_vault):
    """The client sees paths relative to the skill's folder, so a `dist` folder above the skill refuses nothing."""
    _skill_page(skills_vault, f"{KB}/Skills/dist/omega/SKILL.md", "omega")
    _put_file(skills_vault, f"{KB}/Skills/dist/omega/references/steps.md", b"# Steps\n")
    _refresh(skills_vault)

    assert _client(skills_vault, "unsupported_file") == []


def test_a_skill_within_every_client_limit_is_not_reported(skills_vault):
    _put_file(skills_vault, f"{KB}/Skills/zeta/references/checklist.md", b"# Checklist\n- passport\n")
    _refresh(skills_vault)

    assert _of(skills_vault, skill_findings.CLIENT_LIMIT) == []


def test_the_audit_explains_estimated_lock_file_exemptions_without_flagging_the_files(skills_vault, monkeypatch):
    _client_limits(monkeypatch, text_file_bytes=16, skill_bytes=600)
    _put_file(skills_vault, f"{KB}/Skills/zeta/assets/map.png", b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4)
    _put_file(skills_vault, f"{KB}/Skills/zeta/package-lock.json", b'{"lockfileVersion": 3, "packages": {}}\n' + b" " * 700)
    _refresh(skills_vault)

    report = _report(skills_vault)
    assert report["metadata"]["skill_scan_estimate"] == claude_skill_limits.load().lock_file_estimate
    assert not any(f.get("meta", {}).get("limit") == "skill_bytes" for f in report["findings"])
    named = [path for finding in report["findings"] for path in finding.get("paths") or ()]

    assert "SKILL.md" in named  # the shrunk limit does bite a scanned file
    assert "assets/map.png" not in named and "package-lock.json" not in named


def test_a_skill_the_extension_never_lists_does_not_count_toward_a_clients_per_server_limit(skills_vault, monkeypatch):
    """A name outside the format keeps the skill off the client's list, so it takes none of the client's places."""
    _client_limits(monkeypatch, skills_per_server=3)
    _write(skills_vault, f"{KB}/Skills/odd/SKILL.md", "---\nname: Odd_Name\ndescription: Use when odd.\n---\n\n# Odd\n")
    _refresh(skills_vault)

    assert [finding.meta["name"] for finding in _of(skills_vault, skill_findings.INVALID_NAME)] == ["Odd_Name"]
    assert _client(skills_vault, "skills_per_server") == []


def _listed(root: Path) -> list[str]:
    listed = skills_extension.list_skills(root, principal.owner_principal(surface="library"), None)
    return [entry["frontmatter"]["name"] for entry in listed["skills"]]


def test_a_stable_skill_name_with_spaces_is_reported_as_invalid(skills_vault):
    _write(skills_vault, BAD, '---\nname: " padded "\ndescription: Use for a padding check.\n---\n\n# Check\n')
    _refresh(skills_vault)

    findings, coverage, _ = skill_findings.check(skills_vault)
    assert coverage == "complete"
    assert [finding.meta for finding in findings if finding.path == BAD] == [
        {"class": skill_findings.INVALID_NAME, "name": " padded "},
    ]
    assert "padded" not in _listed(skills_vault)


def test_a_skill_with_frontmatter_past_its_expansion_budget_is_reported_and_withheld(skills_vault, monkeypatch):
    monkeypatch.setattr(vault, "_SKILL_FRONTMATTER_BYTES", 350)
    _write(skills_vault, BAD, (
        "---\nname: bad\ndescription: Use for an expansion check.\n"
        "common: &label Repeat this shared caption across the sample categories.\n"
        "categories: [*label, *label, *label, *label]\n---\n\n# Check\n"
    ))
    _refresh(skills_vault)

    findings = [finding for finding in _findings(skills_vault) if finding.path == BAD]
    assert [finding.meta for finding in findings] == [
        {"class": skill_findings.WITHHELD, "reason": skill_serving.FRONTMATTER_LIMIT},
    ]
    assert "size, nesting, or merge limit" in findings[0].detail
    listed = _listed(skills_vault)
    assert "bad" not in listed and "alpha" in listed


def test_a_merge_over_the_parser_budget_gets_an_inspection_finding_after_catalogue_refresh(skills_vault, monkeypatch):
    monkeypatch.setattr(vault, "_YAML_MERGE_PAIRS", 3)
    _write(skills_vault, BAD, (
        "---\nname: bad\ndescription: Check merged settings.\n"
        "defaults: &defaults {mode: normal, label: example}\n"
        "settings: {<<: *defaults, mark: checked}\n---\n\n# Check\n"
    ))
    _refresh(skills_vault)

    findings, coverage, _ = skill_findings.check(skills_vault)
    assert coverage == "complete"
    assert [finding.meta for finding in findings if finding.path == BAD] == [
        {"class": skill_findings.INVALID_FRONTMATTER, "reason": skill_serving.FRONTMATTER_LIMIT},
    ]
    listed = _listed(skills_vault)
    assert "bad" not in listed and "alpha" in listed


def test_a_skill_that_is_nested_too_deeply_is_told_to_flatten_it(skills_vault):
    _write(skills_vault, BAD, (
        "---\nname: bad\ndescription: Use for a nesting check.\nsteps: " + "[" * 100 + "]" * 100 + "\n---\n\n# Check\n"
    ))
    _refresh(skills_vault)

    [finding] = [finding for finding in _findings(skills_vault) if finding.path == BAD]
    assert finding.meta == {"class": skill_findings.INVALID_FRONTMATTER, "reason": skill_serving.FRONTMATTER_LIMIT}
    assert "nested deeper than 64 levels" in finding.detail and "merge" not in finding.detail
    assert finding.proposed_fix == "Flatten its lists and mappings."


@pytest.mark.parametrize(
    ("line", "reason", "secret"),
    [
        ("ratio: .nan", skill_serving.NO_JSON, None),
        ("detail: !!binary YQ==", skill_serving.NO_JSON, None),
        ('detail: {true: one, "true": two}', skill_serving.KEY_COLLISION, None),
        ("detail: {true: one, 1: two}", skill_serving.KEY_COLLISION, None),
        ("detail: {<<: {true: one}, 1: two}", skill_serving.KEY_COLLISION, None),
        ("k" * 1023 + ": long", skill_serving.LONG_KEY, None),
        ('password: "\\x68unter2hunter2hunter2"', skill_serving.CREDENTIAL, "hunter2hunter2hunter2"),
        ("password: hunter2hunter2hunter2", skill_serving.CREDENTIAL, "hunter2hunter2hunter2"),
    ],
    ids=[
        "number-with-no-json-spelling",
        "binary-with-no-json-spelling",
        "keys-with-the-same-json-spelling",
        "keys-merged-by-permissive-yaml",
        "merged-keys-with-different-yaml-types",
        "key-past-the-yaml-limit",
        "escaped-credential",
        "plain-credential",
    ],
)
def test_a_skill_the_extension_withholds_is_one_finding_that_says_why_and_takes_no_place_in_a_clients_list(
    skills_vault, monkeypatch, line, reason, secret,
):
    """The fixture's three listed skills fill the client's places; the withheld fourth takes none."""
    _client_limits(monkeypatch, skills_per_server=3)
    odd = f"{KB}/Skills/odd/SKILL.md"
    _write(skills_vault, odd, f"---\nname: odd\ndescription: Use when odd.\n{line}\n---\n\n# Odd\n")
    _refresh(skills_vault)

    found = [finding for finding in _findings(skills_vault) if finding.path == odd]

    assert [finding.meta for finding in found] == [{"class": skill_findings.WITHHELD, "reason": reason}]
    assert "does not show it" in found[0].detail and found[0].proposed_fix
    assert secret is None or secret not in json.dumps(found[0].as_dict())
    assert _client(skills_vault, "skills_per_server") == []
    assert "odd" not in _listed(skills_vault)


def test_a_skill_with_a_file_the_server_cannot_read_is_withheld_and_its_finding_names_the_file(skills_vault, monkeypatch):
    steps = f"{KB}/Skills/zeta/references/steps.md"
    _put_file(skills_vault, steps, b"# Steps\n")
    _refresh(skills_vault)
    assert _of(skills_vault, skill_findings.WITHHELD) == []
    open_binary = reserved_paths.open_generic_binary
    read = skill_serving.read

    @contextmanager
    def refuse_open(root, ref, **kwargs):
        if ref == steps:
            raise reserved_paths.ReservedPathLeafError("IO_REFUSED")
        with open_binary(root, ref, **kwargs) as source:
            yield source

    monkeypatch.setattr(reserved_paths, "open_generic_binary", refuse_open)
    monkeypatch.setattr(skill_serving, "read", lambda root, ref: None if ref == steps else read(root, ref))

    (found,) = _of(skills_vault, skill_findings.WITHHELD)

    assert (found.path, found.meta["reason"], found.paths) == (
        f"{KB}/Skills/zeta/SKILL.md", skill_serving.UNREADABLE, ["references/steps.md"],
    )
    assert "zeta" not in _listed(skills_vault) and "alpha" in _listed(skills_vault)


def test_a_file_name_the_server_cannot_open_does_not_stop_the_skills_audit(skills_vault):
    relative = "references/notes：steps.md"
    _put_file(skills_vault, f"{KB}/Skills/zeta/{relative}", b"# Steps\n")
    _refresh(skills_vault)

    (found,) = _of(skills_vault, skill_findings.WITHHELD)

    assert (found.path, found.meta["reason"], found.paths) == (
        f"{KB}/Skills/zeta/SKILL.md", skill_serving.UNREADABLE, [relative],
    )
    listed = _listed(skills_vault)
    assert "zeta" not in listed and "alpha" in listed


def test_a_stored_file_without_its_body_is_withheld_instead_of_asking_for_a_repeat(skills_vault, monkeypatch):
    """A body the store keeps missing reads the same on every repeat, so "run again" would never end."""
    steps = f"{KB}/Skills/zeta/references/steps.md"
    _put_file(skills_vault, steps, b"# Steps\n")
    _refresh(skills_vault)
    prefixes = reserved_paths.iter_stored_generic_prefixes

    def body_missing(root, refs, **kwargs):
        refs = list(refs)
        yield from ((ref, None) for ref in refs if ref == steps)
        yield from prefixes(root, [ref for ref in refs if ref != steps], **kwargs)

    monkeypatch.setattr(reserved_paths, "iter_stored_generic_prefixes", body_missing)
    findings, coverage, _ = skill_findings.check(skills_vault)

    (found,) = [finding for finding in findings if finding.meta["class"] == skill_findings.WITHHELD]
    assert (found.meta["reason"], found.paths, coverage) == (skill_serving.UNREADABLE, ["references/steps.md"], "complete")


def test_a_file_deleted_before_its_stored_body_is_read_leaves_partial_coverage(skills_vault, monkeypatch):
    """The store reads a deleted file the way it reads a missing body; only the deleted one must not warn."""
    steps = f"{KB}/Skills/zeta/references/steps.md"
    _put_file(skills_vault, steps, b"# Steps\n")
    _refresh(skills_vault)
    prefixes = reserved_paths.iter_stored_generic_prefixes

    def deleted_first(root, refs, **kwargs):
        refs = list(refs)
        if steps in refs:
            (root / steps).unlink()
            yield steps, None
        yield from prefixes(root, [ref for ref in refs if ref != steps], **kwargs)

    monkeypatch.setattr(reserved_paths, "iter_stored_generic_prefixes", deleted_first)
    findings, coverage, _ = skill_findings.check(skills_vault)

    assert coverage == "partial"
    assert not [finding for finding in findings if finding.meta["class"] == skill_findings.WITHHELD]


def test_a_file_removed_while_inspection_opens_it_leaves_partial_coverage(skills_vault, monkeypatch):
    skill = f"{KB}/Skills/zeta/SKILL.md"
    steps = f"{KB}/Skills/zeta/references/steps.md"
    _put_file(skills_vault, steps, b"# Steps\n")
    _refresh(skills_vault)
    open_binary = reserved_paths.open_generic_binary

    @contextmanager
    def remove_on_open(root, ref, **kwargs):
        if ref == steps:
            (root / ref).unlink(missing_ok=True)
        with open_binary(root, ref, **kwargs) as source:
            yield source

    monkeypatch.setattr(reserved_paths, "open_generic_binary", remove_on_open)
    findings, coverage, _ = skill_findings.check(skills_vault)

    skipped = [finding for finding in findings if finding.meta["class"] == skill_findings.NOT_CHECKED]
    assert coverage == "partial"
    assert [finding.path for finding in skipped] == [skill]
    assert "zeta" in _listed(skills_vault)


def test_an_impossible_date_gets_a_frontmatter_finding_instead_of_missing_fields(skills_vault):
    _write(skills_vault, BAD, "---\nname: bad\ndescription: Check a date.\nupdated: 2026-02-30\n---\n\n# Bad\n")
    _refresh(skills_vault)

    (found,) = [finding for finding in _findings(skills_vault) if finding.path == BAD]

    assert found.meta["class"] == skill_findings.INVALID_FRONTMATTER
    assert "date that does not exist" in found.proposed_fix


def test_a_file_removed_while_building_the_list_is_left_out_of_the_refreshed_manifest(skills_vault, monkeypatch):
    steps = f"{KB}/Skills/zeta/references/steps.md"
    _put_file(skills_vault, steps, b"# Steps\n")
    _refresh(skills_vault)
    read = skill_serving.read

    def remove_on_read(root, ref):
        if ref == steps:
            (root / ref).unlink()
        return read(root, ref)

    monkeypatch.setattr(skill_serving, "read", remove_on_read)
    listing = skills_extension.list_skills(skills_vault, principal.owner_principal(surface="library"), None)

    (skill,) = [entry for entry in listing["skills"] if entry["frontmatter"]["name"] == "zeta"]
    assert [resource["uri"] for resource in skill["resources"]] == ["skill://zeta/SKILL.md"]
    assert not _of(skills_vault, skill_findings.WITHHELD)


def test_more_live_skills_than_a_client_lists_is_one_finding(skills_vault, monkeypatch):
    """Each server shows at most the client's per-server number of skills; the extra ones never load there."""
    _client_limits(monkeypatch, skills_per_server=2)

    (found,) = _client(skills_vault, "skills_per_server")

    assert found.severity == "warn"
    assert "3 skills" in found.detail and "up to 2 skills per server" in found.detail
    assert "Recall and read_page" in found.detail and found.proposed_fix

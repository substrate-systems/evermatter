"""Each quick step of a corpus build gives what the general step gives.

A build runs these steps once for each page, unit or link of the vault, so they skip work whose result is known.
Every identity, fingerprint and hash that a release stored depends on them, so the general form is written out here.
"""

from __future__ import annotations

import hashlib
import json
import posixpath
import uuid
from dataclasses import fields, replace
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
import yaml

from evermatter import (
    access,
    activation,
    memory_refs,
    relation_registry,
    semantic_contract,
    semantic_units,
    state_paths,
    vault,
)
from evermatter.governance import egress
from evermatter.governance.principal import RequestPrincipal, request_scope

PARENT = "evermatter://memory/0d5c2c1e-7a55-4b7c-9d0e-3c1f0a2b4c5d"
UNITS = (
    "- [risk] The tide is \"high\" \\ tonight \u2028 \u00e9 #harbour ^one\n"
    "- [risk] The \"low\" tide \\ \u00e9 ^two\n- [Risk, decision] The tide turns\n- [risk] The tide turns\n- [risk] The tide turns\n"
    "- [no such category] The tide waits\n\n"
    "## Decision\n- category: configuration, risk\n\nBody `code`.\n"
)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _notes(root: Path, pages: dict[str, str]) -> Path:
    folder = root / "Knowledge Base" / "Notes" / "Insights"
    folder.mkdir(parents=True, exist_ok=True)
    for name, body in pages.items():
        (folder / f"{name}.md").write_text(f"---\ntype: insight\ntitle: {name}\n---\n\n{body}\n", encoding="utf-8")
    return root


def test_a_units_fingerprint_is_the_hash_of_its_whole_payload() -> None:
    units = semantic_units.parse_semantic_units(UNITS, parent_ref=PARENT).units
    assert {bool(unit.anchor) for unit in units} == {True, False}
    for unit in units:
        payload = {"schema": semantic_units._IDENTITY_SCHEMA, "signature": semantic_units._semantic_unit_signature(unit)}
        payload |= {"binding": "anchor", "anchor": unit.anchor} if unit.anchor else {"binding": "anonymous", "occurrence": 3}
        assert semantic_units.fingerprint_semantic_unit(unit, occurrence=3) == _sha(_json(payload))


def test_an_occurrence_key_is_the_hash_of_its_json_list() -> None:
    found = semantic_units.structural_occurrences(semantic_units.scan_semantic_units(UNITS, path="a.md"))
    assert len({item.form for item in found}) == 2
    for item in found:
        payload = [
            semantic_units.STRUCTURAL_FORMAT, item.form, item.span.start_offset, item.span.end_offset, item.source_hash,
        ]
        expected = "occurrence:" + _sha(json.dumps(payload, separators=(",", ":")))
        assert semantic_units.occurrence_key(item.form, item.span, item.source_hash) == expected


def test_a_unit_with_resolved_categories_is_what_its_constructor_makes() -> None:
    """The quick copy skips the constructor, so a category that it leaves unnormalised would show here."""
    units = semantic_units.parse_semantic_units(UNITS, parent_ref=PARENT).units
    assert any(unit.extra_categories for unit in units)
    for unit in units:
        rebuilt = semantic_units.SemanticUnit(**{item.name: getattr(unit, item.name) for item in fields(unit)})
        assert rebuilt == unit


def test_a_page_parses_the_same_with_and_without_its_scan() -> None:
    for text in (UNITS, UNITS.split("##")[0], "", "No unit.\n", UNITS.replace("\n", "\r\n")):
        scan = semantic_units.scan_semantic_units(text, path="a.md")
        assert semantic_units.parse_semantic_units(
            text, parent_ref=PARENT, path="a.md", candidates=scan,
        ) == semantic_units.parse_semantic_units(text, parent_ref=PARENT, path="a.md")


@pytest.mark.parametrize("text", ["", "Plain [[Pier]] ~~struck~~\n", "    indented\n", "~~ ~ ~~\n"])
def test_a_text_without_code_is_its_own_mask(text: str) -> None:
    # A code span that is added after the text makes the scan run, and changes nothing before itself.
    assert vault._mask_code_spans(text) == vault._mask_code_spans(f"{text}\n\n`x`")[: len(text)] == text


@pytest.mark.parametrize("block", [
    "a: text\nb: 'quoted'\nc: \"es\\u0063aped\"\nd: |\n  one\n  two\n",
    "a: 1\nb: 1.5\nc: true\nd: null\ne:\nf: 2026-01-02\ng: 1_000\nh: 0x1f\ni: yes\n",
    "a: !!str 12\nb: !!int '12'\n!!str 3: x\n4: y\ntrue: z\nnull: w\n",
    "a: &x text\nb: *x\nc: &y {d: 1}\ne: *y\n*x : f\n",
    "base: &b {a: 1, c: 2}\nuse:\n  <<: *b\n  e: 3\nmany:\n  <<: [*b, {d: 4}]\n",
    "=: value\nb: {=: nested}\n",
    "a: [x, {b: [1, y]}, [z]]\n'': empty\n",
])
def test_a_header_reads_as_the_general_loader_reads_it(block: str) -> None:
    quick, general = (yaml.load(block, Loader=loader) for loader in (vault._UniqueKeySafeLoader, yaml.SafeLoader))
    assert quick == general
    assert repr(quick) == repr(general)


@pytest.mark.parametrize("block", ["a: 1\na: 2\n", "a: x\n'a': y\n", "b: {c: 1, c: 1}\n", "1: x\n1.0: y\n", "&k a: 1\n*k : 2\n",
    "a: &b {c: 1}\nd: {<<: *b, c: 2}\n"])
def test_a_header_with_a_repeated_key_is_still_refused(block: str) -> None:
    with pytest.raises(vault._DuplicateYamlKey):
        yaml.load(block, Loader=vault._UniqueKeySafeLoader)


def test_a_header_with_an_unhashable_key_is_still_refused() -> None:
    with pytest.raises(yaml.constructor.ConstructorError):
        yaml.load("[a, b]: x\n", Loader=vault._UniqueKeySafeLoader)


ID = "0d5c2c1e-7a55-4b7c-9d0e-3c1f0a2b4c5d"


@pytest.mark.parametrize("value", [
    ID, ID.upper(), f" {ID}\n", f"{ID}\n", ID.replace("-", ""), f"{{{ID}}}", f"urn:uuid:{ID}", ID[:-1], f"{ID}0",
    ID.replace("0", "\u0660"), "", None, 7, uuid.UUID(ID), "0" * 8 + "-0000-0000-0000-" + "0" * 12,
])
def test_an_id_normalises_as_the_uuid_parse_does(value: object) -> None:
    try:
        expected = str(uuid.UUID(str(value or "").strip()))
    except ValueError:
        expected = None
    assert memory_refs.normalize_id(value) == expected


def test_a_frozen_mapping_keeps_the_order_of_the_general_key() -> None:
    for value in (
        {"b": 1, "a'": 2, 'a"': 3, "\u00e9": 4, "B": 5, "\n": 6, "": 7}, {1: "a", "1": "b", None: "c", 2.5: "d"}, {},
    ):
        frozen = semantic_contract._freeze(value)
        assert list(frozen) == sorted(value, key=semantic_contract._stable_value_key)
        assert dict(frozen) == value


@pytest.mark.parametrize("path", [
    "Notes/a.md", "a.md", ".hidden/a.md", "Notes/a b.md", "Notes/.md", "Notes//a.md", "Notes/./a.md", "Notes/../a.md",
    "/a.md", "./a.md", "../a.md", "Notes\\a.md", "C:a.md", "Notes/a.md/", "Notes/a.MD", "Notes/a.txt", "", ".md",
])
def test_a_plain_page_path_is_one_that_the_general_check_returns(path: str) -> None:
    general = PurePosixPath(path.replace("\\", "/"))
    plain = semantic_contract._is_plain_page_path(path)
    if plain:
        assert general.as_posix() == path
        assert not general.is_absolute() and not {"", ".", ".."} & set(general.parts) and general.suffix == ".md"
        assert semantic_contract.StableIdentityEntry(path, None).path == path
    assert plain == (path in {"Notes/a.md", "a.md", ".hidden/a.md", "Notes/a b.md"})


def test_a_repeated_link_target_resolves_as_each_page_alone_resolves_it(tmp_path: Path) -> None:
    """`#anchor` alone names the page that holds it, so two pages must not share that target."""
    body = "# Tide\n\n- [risk] A tide ^one\n\n- supports [[#one]]\n- supports [[Pier]]\n- supports [[Pier#Deck|the deck]]\n- supports [[Lost]]"
    root = _notes(tmp_path, {"First": body, "Second": body, "Pier": "# Deck\n\nWood."})
    context = semantic_contract.build_corpus_context(root)
    resolver = vault.WikilinkResolver(root)
    seen = {}
    for fact in context.relation_facts:
        status, target, anchor, alias = semantic_contract._resolve_target(
            root, fact.raw_target, resolver, source_path=fact.logical_source_path,
        )
        expected = status, target, anchor, alias
        assert (fact.target_status, fact.resolved_target_path, fact.target_anchor, fact.target_alias) == expected
        seen[fact.logical_source_path, fact.raw_target] = target
    own = {target for (_path, raw), target in seen.items() if raw.startswith("#")}
    assert own == {f"Knowledge Base/Notes/Insights/{name}.md#one" for name in ("First", "Second")}
    assert len(seen) == 8


def test_a_relation_shared_by_a_batch_keeps_each_pages_project_and_type(tmp_path: Path) -> None:
    """Defect: the second page takes the first one's answer for a relation that its own project or type does not allow."""
    registry = relation_registry.load_registry(proposal={"schema_version": 1, "extensions": {
        "harbour.moors": {"parent": "supports", "description": "Moors", "scope": {"projects": ["alpha"]}},
        "harbour.charts": {"parent": "supports", "description": "Charts", "scope": {"page_types": ["insight"]}},
    }})
    root = _notes(tmp_path, {"Pier": "Wood."})
    headers = {"Alpha": ("insight", "project: alpha\n"), "Beta": ("insight", "project: beta\n"), "Gamma": ("pattern", "project: alpha\n")}
    for name, (page_type, project) in headers.items():
        (root / "Knowledge Base" / "Notes" / "Insights" / f"{name}.md").write_text(
            f"---\ntype: {page_type}\ntitle: {name}\n{project}---\n\n## Relations\n"
            "- harbour.moors [[Pier]]\n- harbour.charts [[Pier]]\n", encoding="utf-8")
    context = semantic_contract.build_corpus_context(root, registry=registry)
    refused = {
        (PurePosixPath(fact.logical_source_path).stem, fact.raw_relation): fact.registry_status == "scope_violation"
        for fact in context.relation_facts
    }
    assert refused == {
        ("Alpha", "harbour.moors"): False, ("Alpha", "harbour.charts"): False,
        ("Beta", "harbour.moors"): True, ("Beta", "harbour.charts"): False,
        ("Gamma", "harbour.moors"): False, ("Gamma", "harbour.charts"): True,
    }


@pytest.mark.parametrize("rel", [
    "Knowledge Base/Notes/Insights/Tide.md", "Knowledge Base/Notes/index.md", "Knowledge Base/Notes/LOG.md",
    "Knowledge Base/Notes/closed/Tide.md", "Knowledge Base/Notes/held/Tide.md", "Elsewhere/Tide.md",
])
def test_the_tier_by_vault_path_is_the_tier_by_file_path(tmp_path: Path, rel: str) -> None:
    root = _notes(tmp_path, {})
    access.access_config_path(root).write_text("excluded: [Notes/closed]\nreadonly: [Notes/held]\n", encoding="utf-8")
    for tags in ([], ["harbour"], ["index"], "text"):
        page = SimpleNamespace(path=root / rel, rel_path=rel, frontmatter={"type": "insight", "tags": tags}, tags=[])
        assert activation.placed_tier_at(root, page) == activation.placed_tier(root, page)


def test_the_context_is_built_once_with_its_inventory(tmp_path: Path, monkeypatch) -> None:
    root = _notes(tmp_path, {"First": "- [risk] A tide.", "Second": "Body."})
    made, real = [], semantic_contract.SemanticCorpusContext.__post_init__
    monkeypatch.setattr(
        semantic_contract.SemanticCorpusContext, "__post_init__", lambda self: (made.append(self), real(self))[1],
    )
    context = semantic_contract._corpus_context_of_every_page(
        root, candidate=None, relation_definitions=relation_registry.core_registry(),
        language=semantic_contract.semantic_language_registry.core_registry(),
    )
    assert len(made) == 1
    assert context.capture_inventory is not None
    assert replace(context) == context


# --- The access rules are read once for a build ---


def _tiers(context) -> dict[str, bool]:
    return {PurePosixPath(path).stem: state.eligible_governed for path, state in context.pages.items()}


@pytest.mark.parametrize("before", [None, "excluded: [Notes/Other]\n", "readonly: [Notes/Insights]\n"])
def test_an_access_rule_that_changes_during_a_build_holds_for_every_page(tmp_path: Path, monkeypatch, before) -> None:
    """The build holds the rules that it read first. A page that it judged before the change must not keep that answer."""
    root = _notes(tmp_path, {name: f"- [risk] Tide {name}." for name in ("First", "Second", "Third")})
    config = access.access_config_path(root)
    if before is not None:
        config.write_text(before, encoding="utf-8")
    after = "excluded: [Notes/Insights/First.md, Notes/Insights/Third.md]\n"
    parsed, real = [], semantic_contract._parse_page_state

    def parse(*args, **kwargs):
        state = real(*args, **kwargs)
        parsed.append(state.path)
        if len(parsed) == 2:
            config.write_text(after, encoding="utf-8")
        return state

    monkeypatch.setattr(semantic_contract, "_parse_page_state", parse)
    changed = semantic_contract.build_corpus_context(root)
    assert len(parsed) > 3
    monkeypatch.setattr(semantic_contract, "_parse_page_state", real)
    fresh = semantic_contract.build_corpus_context(root)
    assert _tiers(changed) == _tiers(fresh) == {"First": False, "Second": True, "Third": False}


def test_a_build_reads_the_access_rules_as_often_for_many_pages_as_for_few(tmp_path: Path, monkeypatch) -> None:
    reads, real = [], access._policy_signature
    monkeypatch.setattr(access, "_policy_signature", lambda path: reads.append(path) or real(path))
    counts = []
    for number in (1, 30):
        root = _notes(tmp_path, {f"Tide {number} {page}": "Body." for page in range(number)})
        reads.clear()
        semantic_contract.build_corpus_context(root)
        counts.append(len(reads))
    assert counts[1] <= counts[0] + 2


def test_rules_that_cannot_be_opened_are_asked_for_again_by_each_page(tmp_path: Path, monkeypatch) -> None:
    """No stat says when such a file opens, so a held answer could outlive the fault."""
    root = _notes(tmp_path, {})
    access.access_config_path(root).write_text("excluded: [Notes/closed]\n", encoding="utf-8")
    real = access._policy_signature

    def fail(path):
        raise PermissionError("closed")

    monkeypatch.setattr(access, "_policy_signature", fail)
    with access.held_policy(root) as moved:
        monkeypatch.setattr(access, "_policy_signature", real)
        assert access.access_tier(root, "Knowledge Base/Notes/Tide.md") == access.TIER_READ_WRITE
        assert access.access_tier(root, "Knowledge Base/Notes/closed/Tide.md") == access.TIER_EXCLUDED
        assert not moved()


def test_a_build_starts_again_when_another_process_keeps_one_more_folder_closed(tmp_path: Path, monkeypatch) -> None:
    """Beside a fault the rules follow the copy that every process keeps, and that copy moves no stat of the file."""
    monkeypatch.setenv("EVERMATTER_STATE_ROOT", str(tmp_path / "state"))
    root = _notes(tmp_path / "vault", {})
    state_paths.ensure_vault_state_dir(root)
    config = access.access_config_path(root)
    config.write_text("excluded: [Notes/closed]\n", encoding="utf-8")
    assert access.access_tier(root, "Knowledge Base/Notes/closed/Tide.md") == access.TIER_EXCLUDED
    config.write_text("excluded: [Notes/closed]\nread_only: 7\n", encoding="utf-8")
    assert access.unread_rules(root) is not None, "the file has to have a fault"
    copy = state_paths.vault_state_dir(root) / access.KEPT_RULES_FILENAME
    with access.held_policy(root) as moved:
        assert not moved()
        kept = json.loads(copy.read_text(encoding="utf-8"))
        kept.update(fingerprint="another process", excluded=[*kept["excluded"], "Notes/later"])
        copy.write_text(json.dumps(kept), encoding="utf-8")
        assert moved()
    assert access.access_tier(root, "Knowledge Base/Notes/later/Tide.md") == access.TIER_EXCLUDED


def test_the_next_request_follows_an_access_rule_that_changed_during_a_build(tmp_path: Path, monkeypatch) -> None:
    """The build holds the rules that it read, and the request holds the exclusion that it read. Neither holds longer."""
    root = _notes(tmp_path, {name: f"- [risk] Tide {name}." for name in ("First", "Second")})
    config, real = access.access_config_path(root), semantic_contract._parse_page_state
    pending = []

    def parse(*args, **kwargs):
        if pending:
            pending.pop()()
        return real(*args, **kwargs)

    monkeypatch.setattr(semantic_contract, "_parse_page_state", parse)

    def request() -> tuple[dict[str, bool], dict[str, bool]]:
        """What a restricted caller's request holds in its corpus, and which pages its walk filter shows."""
        with state_paths.resolution_scope(), request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
            access.request_indexable_filter(root)
            tiers = _tiers(semantic_contract.build_corpus_context(root))
            keep = egress.release_walk_filter(root)
            return tiers, {
                name: keep is None or keep(f"Knowledge Base/Notes/Insights/{name}.md") for name in ("First", "Second")
            }

    everything, without_first = {"First": True, "Second": True}, {"First": False, "Second": True}
    pending.append(lambda: config.write_text("excluded: [Notes/Insights/First.md]\n", encoding="utf-8"))
    request()
    assert not pending
    assert request() == (without_first, without_first)
    (root / "Knowledge Base/Notes/Insights/Second.md").write_text("---\ntype: insight\n---\n\n- [risk] Ebb.\n")
    pending.append(config.unlink)
    request()
    assert not pending
    assert request() == (everything, everything)


@pytest.mark.parametrize("value", [
    "", "=", "<<", "~", "null", "Null", "nullable", "yes", "No", "on", "true", "True", "TRUE", "truth", "3", "-3", "+3",
    "0o17", "017", "0x1F", "1_000", "3.5", ".5", "-.inf", ".NaN", "1e3", "1.5e+3", "190:20:30", "2026-01-02",
    "2026-1-2", "2026-01-02T03:04:05Z", "2026-01-02 03:04:05 +1", "-", ".", "note", "Ünïcode", "x" * 65, "1" * 70,
])
@pytest.mark.parametrize("implicit", [(True, False), (False, True), (False, False)])
def test_a_plain_scalar_has_the_tag_that_the_schema_gives(value: str, implicit: tuple[bool, bool]) -> None:
    ours, general = vault._BoundedMergeSafeLoader(""), vault._YAML_SAFE_LOADER("")
    for _ in range(2):
        assert ours.resolve(yaml.ScalarNode, value, implicit) == general.resolve(yaml.ScalarNode, value, implicit)


def test_a_collection_keeps_the_tag_that_the_schema_gives() -> None:
    ours, general = vault._BoundedMergeSafeLoader(""), vault._YAML_SAFE_LOADER("")
    for kind in (yaml.SequenceNode, yaml.MappingNode):
        for implicit in (True, False):
            assert ours.resolve(kind, None, implicit) == general.resolve(kind, None, implicit)


def test_a_label_resolves_the_same_when_it_is_asked_again() -> None:
    language = semantic_contract.semantic_language_registry
    warm = language.core_registry()
    labels = ("Decision", "decision", " DECISION ", "evidence", "Rationale", "No such heading", "")
    for _ in range(2):
        for projects in ((), ("alpha",), ("alpha", "beta")):
            for page_type in (None, "insight"):
                for ask in ("resolve_heading", "resolve_category", "resolve_kind"):
                    for label in labels:
                        # A copy holds no resolution yet, so nothing kept can answer for both sides.
                        fresh = language.for_attached_projects(replace(warm), projects)
                        kept = language.for_attached_projects(warm, projects)
                        assert getattr(kept, ask)(label, page_type=page_type) == getattr(fresh, ask)(
                            label, page_type=page_type)


def test_a_registry_keeps_a_bounded_number_of_short_labels(monkeypatch) -> None:
    """Defect: a long heading, or one more heading than any other vault has, stays in memory with its registry."""
    language = semantic_contract.semantic_language_registry
    monkeypatch.setattr(language, "_RESOLUTIONS_MAX", 3)
    registry = replace(language.core_registry())
    view = language.for_attached_projects(registry, ("alpha",))
    longest = "d" * language._KEPT_LABEL_CHARS
    asked = [longest + "x", longest, "Decision", "Evidence", "Rationale", "Aim"]
    answers = [view.resolve_heading(label) for label in asked]
    assert [label for _surface, label, _projects, _type in registry._resolution_cache] == asked[1:4]
    assert [view.resolve_heading(label) for label in asked] == answers


def test_a_label_in_a_scope_is_kept_apart_by_project_and_page_type() -> None:
    language = semantic_contract.semantic_language_registry
    asked: list[tuple[str, str | None, str | None]] = []

    class Registry:
        _resolution_cache: dict = {}

        def resolve_heading(self, raw, *, project=None, page_type=None):
            asked.append((raw, project, page_type))
            status = "resolved" if project == "beta" else "scope_violation"
            return language.LabelResolution(raw, raw, f"{project}/{page_type}", status, None)

    def resolved(projects, page_type):
        return language.for_attached_projects(Registry(), projects).resolve_heading("Aim", page_type=page_type).resolved

    for _ in range(2):
        assert resolved(("alpha", "beta"), "insight") == "beta/insight"
        assert resolved(("alpha",), "insight") == "alpha/insight"
        assert resolved(("alpha",), None) == "alpha/None"
        assert resolved((), None) == "None/None"
    assert len(asked) == len(set(asked)) + 1  # Two attached sets ask `alpha` with `insight`; a repeat asks nothing.


@pytest.mark.parametrize("name", ["Hub.md", "HUB.md", "topic-hub.md", "a.b-hub.md", ".hidden.md", "no-suffix", "index.md"])
def test_the_name_rules_read_a_path_text_as_a_path(name: str) -> None:
    assert (name, posixpath.splitext(name)[0]) == (PurePosixPath("Notes/" + name).name, PurePosixPath("Notes/" + name).stem)


@pytest.mark.parametrize("rel", [
    "Knowledge Base/Notes/Tide.md", "Tide.md", " Tide.md", "a/b", "a//b", "a/./b", "./a", "a/../b", "/a/b", "a/", "", ".",
    "a\\b", "a\x00b", "~/a", "a/\nb",
])
def test_a_canonical_text_path_is_the_path_that_the_general_rule_returns(rel: str) -> None:
    from evermatter import recall_policy

    for root in (Path("/vault"), Path("/"), Path("vault")):
        assert recall_policy._vault_relative(root, rel) == _general_relative(root, rel)
    assert recall_policy._vault_relative(Path("/vault"), "/vault/a/b") == "a/b"


def _general_relative(root: Path, rel: str) -> str | None:
    """The rule by whole path parts, from the text as it is spelled."""
    if "\\" in rel or "\x00" in rel:
        return None
    path = Path(rel) if Path(rel).is_absolute() else root / rel
    try:
        kept = path.relative_to(root).as_posix()
    except ValueError:
        return None
    return None if {"", ".", ".."} & set(kept.split("/")) else kept

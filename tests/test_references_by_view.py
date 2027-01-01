"""A restricted caller's answers judge each reference by what that caller may see, whatever door gives the text.

Every test compares twins: the page that a text names is withheld in A, absent in B, and C withholds another page.
"""

from __future__ import annotations

import html
import itertools
import json
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from _hidden_by import hidden_by as hidden_by
from _vault_backend import coordinator_url as coordinator_url
from _vault_backend import page_bytes
from _vault_backend import vault_backend as vault_backend
from test_derived_identifier_egress import (
    AUDIENCES,
    NOTES,
    WITHHELD_DIR,
    _call,
    _filler,
    _materialize,
    _page,
    _principal,
    _reset,
    _text,
    _twins,
    _writer,
)
from test_derived_identifier_egress import granted_writer as granted_writer

from evermatter import commands, extraction_parts, find, page_ids, page_names
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.governance import egress, lifecycle, policy
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.source_capture import SourceCaptureError

GONE = egress.UNAVAILABLE_REFERENCE
PROBE = f"{NOTES}/probe.md"
_ID = "6f1f3a52-3c55-4d0b-9a53-0c4f6b0f7a11"

#: Each spelling of a reference to one page: `{n}` is its file name, `{s}` a file name with spaces in the same folder.
FORMS = (
    "[[{n}]]", "[[{n}|the label]]", "![[{n}]]", "[[{n}#Part]]", "[[{n}|a [x] b]]", "[[Hidden Draft]]",
    "[[Withheld/{n}]]", "[[../Withheld/{n}]]", "[[/Withheld/{n}]]", "[[Notes/Withheld/{n}.md]]",
    "Knowledge Base/Notes/Withheld/{n}.md", "Knowledge Base/Notes/Withheld/{n}", "Notes/Withheld/{n}.md",
    "/Knowledge Base/Notes/Withheld/{n}.md", "./Knowledge Base/Notes/Withheld/{n}.md",
    "../../Knowledge Base/Notes/Withheld/{n}.md", "~/Knowledge Base/Notes/Withheld/{n}.md",
    "/srv/vault/Knowledge Base/Notes/Withheld/{n}.md", "./Notes/Withheld/{n}.md", "/Notes/Withheld/{n}",
    r"Knowledge Base\Notes\Withheld\{n}.md", r"Notes\Withheld\{n}.md",
    "Knowledge%20Base/Notes/Withheld/{n}.md", "Knowledge%20Base%2FNotes%2FWithheld%2F{n}.md",
    "Knowledge Base%2FNotes%2FWithheld%2F{n}.md", "Notes%2fWithheld%2f{n}.md", "file:///srv/Knowledge%20Base/Notes/Withheld/{n}.md",
    "Knowledge Base/Notes/Withheld/{s}.md", "Knowledge Base/Notes/Withheld/{s}", "`Notes/Withheld/{s}`",
    "[c](Notes/Withheld/{n}.md)", "[c](Withheld/{n}.md)", "[c](Withheld/{n})", "[c]({n}.md)", "[c](./Withheld/{n}.md)",
    "[c](../Notes/Withheld/{n}.md)", "[c](<Withheld/{s}.md>)", "[c](<Withheld/{s}>)", "[c](Withheld/{s}.md)",
    '[c](Withheld/{n}.md "tip")', "[c](Withheld/{n}.md#part)", "![c](Withheld/{n}.png)", "![c](<Withheld/{s}.png>)",
    "[r]: Withheld/{n}.md", "[r]: <Withheld/{s}.md>", '<a href="Withheld/{n}.md">c</a>', "<a href='Withheld/{n}'>c</a>",
    "<img src=Withheld/{n}.png>", "obsidian://open?vault=main&file=Notes%2FWithheld%2F{n}",
    f"evermatter://memory/{_ID}", "evermatter://vault/Knowledge%20Base/Notes/Withheld/{n}.md",
    "Notes/Withheld/quiet work/{n}.md", "Knowledge Base/Notes/Withheld/north, {n}.md", "Notes/Withheld/north's {n}.md",
    "Notes/Withheld & {n}/(draft) {s}.md", "Notes%5CWithheld%5C{n}.md", "Notes&#47;Withheld&#x2F;{n}.md",
    "%5B%5B{n}%5D%5D", "&#91;&#91;{n}&#93;&#93;", r"\[\[{n}\]\]", r"\[c\](Withheld/{n}.md)",
)
NAME, SPACED = "quiet-otter", "quiet plan for spring"
_TOLD = ("quiet", "otter", "spring", "Hidden Draft", _ID)
#: The hidden pages link the visible page `lonely`, by its name and by its path, so a reader of its
#: links can tell them.
_SECRET = _page(
    "Hidden Draft",
    "Withheld body text on [[lonely]].\n\n- [decision] hold [[lonely]]\n\n"
    "## Relations\n\n- supports [[Notes/lonely]]",
    type="insight",
    title="Hidden Draft",
    exomem_id=_ID,
)
WITHHELD = {
    f"{WITHHELD_DIR}/{NAME}.md": _SECRET,
    f"{WITHHELD_DIR}/{SPACED}.md": _page(
        "Spaced", "Withheld body text on [[Notes/lonely]].", type="insight"
    ),
    f"{WITHHELD_DIR}/{NAME}.png": "picture",
    f"{WITHHELD_DIR}/{SPACED}.png": "picture",
}


def _forms() -> list[str]:
    return [form.replace("{n}", NAME).replace("{s}", SPACED) for form in FORMS]


def _probe() -> str:
    """A page that writes every form, one a line, in its prose and in its units."""
    lines = [f"{form}" for form in _forms()]
    units = [f"- [decision] probe{index} cites {form}" for index, form in enumerate(_forms()) if not form.startswith("[r]")]
    return "\n".join([
        "---", "type: insight", "title: Probe of [[quiet-otter]]", "summary: see [[quiet-otter]]", "related: [[quiet-otter]]",
        "up: [[quiet-otter]]", 'sources: ["[[quiet-otter]]", "[[Notes/Withheld/quiet-otter]]", "Withheld/quiet-otter.md"]', "---",
        "# Probe of [[quiet-otter]]", "", "\n\n".join(lines), "", "## See [[quiet-otter]]", "", *units,
        "", "## Relations", "", "- relates_to [[quiet-otter]]", "- supports [[Notes/Withheld/quiet-otter]]", ""])


def _terse_probe() -> str:
    """A page whose every part is short, so that nothing but the reference itself shows that a part was taken from it."""
    return "\n".join([
        "---", "type: insight", "title: Probe", "related: [[quiet-otter]]", "---", "# Probe", "", "Probe cites.", "",
        "- [decision] cites [[quiet-otter]] #probe", "- [decision] cites [c](Withheld/quiet-otter)", "",
        "## See [[quiet-otter]]", "", "- [decision] probe cites", "  Notes/Withheld/quiet-otter.md", "",
        "## Relations", "", "- relates_to [[quiet-otter]]", "- supports [[Notes/Withheld/quiet-otter]]", ""])


def _same(answers: dict[str, Any], label: object = "") -> Any:
    assert _text(answers["A"]) == _text(answers["B"]), label
    assert _text(answers["C"]) == _text(answers["B"]), label
    return answers["A"]


def _tells_nothing(value: Any, label: object = "", told: tuple[str, ...] = _TOLD) -> None:
    text = _text(value)
    found = {word: text[max(0, text.find(word) - 60): text.find(word) + 60] for word in told if word in text}
    assert found == {}, label


def _ask(vaults: dict[str, Path], audience: str, command: str, **kwargs: Any) -> dict[str, Any]:
    return {variant: _call(vault, _principal(audience), command, **kwargs) for variant, vault in vaults.items()}


_READS: dict[str, tuple[str, dict[str, Any]]] = {
    "read_memory": ("read_memory", {"path": PROBE, "links": True, "units": True, "include_raw": True}),
    "get": ("get", {"path": PROBE}),
    "fetch": ("fetch", {"id": PROBE}),
    "search": ("search", {"query": "probe cites"}),
    "find": ("find", {"query": "probe cites", "limit": 5}),
    "find-pack": ("find", {"query": "probe cites", "limit": 5, "pack": True}),
    "find-units": ("find", {"query": "cites", "limit": 50, "result_level": "unit", "detail": "full"}),
    "ask_memory": ("ask_memory", {"query": "probe cites", "limit": 5, "detail": "full", "graph_enrich": True}),
    "ask-deep": ("ask_memory", {"query": "probe cites", "deep": True}),
    "context": ("connect_memory", {"operation": "context", "path": PROBE}),
    "context-query": ("connect_memory", {"operation": "context", "query": "probe"}),
    "graph-context": ("connect_memory", {"operation": "graph-context", "path": PROBE, "depth": 2}),
    "context-hidden-title": ("connect_memory", {"operation": "context", "query": "hidden draft"}),
    "context-hidden-name": ("connect_memory", {"operation": "context", "query": "quiet otter"}),
    "graph-query": ("connect_memory", {"operation": "graph-context", "query": "probe"}),
    "graph_context": ("graph_context", {"path": PROBE}),
    "graph-capped": ("graph_context", {"path": PROBE, "depth": 2, "max_nodes": 3, "max_edges": 4}),
    "graph-units": ("graph_context", {"query": "cites", "categories": ["decision"], "max_nodes": 5}),
    "suggest-links": ("connect_memory", {"operation": "suggest-links", "path": PROBE}),
    "suggest-relations": ("connect_memory", {"operation": "suggest-relations", "path": PROBE}),
    "inbound-links": ("connect_memory", {"operation": "inbound-links", "path": f"{NOTES}/lonely.md"}),
    "browse_memory": ("browse_memory", {"path": NOTES}),
    "overview": ("overview", {}),
    "evolution": ("review_memory", {"mode": "evolution", "query": "probe"}),
    "activate_context": ("activate_context", {"turn": "What does the probe page cite?"}),
}


def _wrong_read(vaults: dict[str, Path], audience: str, label: str, command: str, kwargs: dict[str, Any],
                told: tuple[str, ...] = _TOLD) -> str | None:
    """What one read shows of a hidden page, or how the twins differ in it."""
    answers = _ask(vaults, audience, command, **kwargs)
    assert "__error__" not in answers["B"], (label, answers["B"])
    for answer in answers.values():
        if isinstance(answer, dict):
            answer.pop("served_context_id", None)  # A new one for each call.
            # The time since the vault was built.
            (answer.get("lag") or {}).pop("oldest_queued_age_seconds", None)
            (answer.get("seed") or {}).pop("query", None)  # The caller's own words.
            for item in answer.get("items") or ():
                item.pop("first_surfaced_at", None)  # The time of this call.
    texts = {variant: _text(answer) for variant, answer in answers.items()}
    # No assert here: pytest's own difference of two long texts takes minutes.
    for variant in ("A", "C"):
        shared = len(os.path.commonprefix([texts[variant], texts["B"]]))
        if texts[variant] != texts["B"]:
            start = max(0, shared - 100)
            return str({one: texts[one][start : shared + 200] for one in (variant, "B")})
    try:
        _tells_nothing(answers["A"], label, told)
    except AssertionError as error:
        return str(error)[:600]
    return None


@pytest.mark.parametrize("probe", [_probe, _terse_probe])
@pytest.mark.parametrize("audience", AUDIENCES)
def test_every_form_reads_as_the_marker_through_every_read(tmp_path: Path, audience: str, probe: Callable[[], str]) -> None:
    vaults = _twins(tmp_path, {**_filler(), PROBE: probe()}, WITHHELD, audience)

    wrong = {}
    _ask(vaults, audience, "activate_context", turn="What does the probe page cite?")  # Builds the index of names.
    for label, (command, kwargs) in _READS.items():
        if error := _wrong_read(vaults, audience, label, command, kwargs):
            wrong[label] = error
    assert wrong == {}


# The vault is built with no `_access.yaml`.
@pytest.mark.parametrize("hidden_by", ["rule"], indirect=True)
def test_an_exclusion_counts_from_its_first_request_to_its_last(tmp_path: Path) -> None:
    """The vault was read before the exclusion, so each kept answer and each index has the page."""
    vaults = _twins(
        tmp_path, {**_filler(), PROBE: _probe()}, WITHHELD, "external", "Notes/Sealed/**"
    )
    asked = (
        "read_memory",
        "find",
        "find-units",
        "graph-context",
        "inbound-links",
        "context-hidden-title",
        "browse_memory",
    )

    def telling() -> set[str]:
        return {label for label in asked if _wrong_read(vaults, "external", label, *_READS[label])}

    for _ in range(2):  # The first round builds the caches that the second one reads.
        before = telling()
    # The control: without an exclusion each of these reads tells the page.
    assert before == set(asked)

    for vault in vaults.values():
        (vault / "Knowledge Base/_access.yaml").write_text(
            "excluded:\n  - Notes/Withheld\n", encoding="utf-8"
        )
    assert telling() == set()
    for vault in vaults.values():
        (vault / "Knowledge Base/_access.yaml").unlink()
    assert telling() == before


# Without a rule only `_access.yaml` hides a page.
@pytest.mark.parametrize("hidden_by", ["excluded"], indirect=True)
@pytest.mark.parametrize(
    ("name", "found"),
    [("quiet-otter.png", True), ("__exomem_raw_v1__otter.png", False)],
    ids=["ordinary", "protected-name"],
)
def test_a_page_is_found_whether_its_excluded_parent_exists_or_not(
    tmp_path: Path, name: str, found: bool
) -> None:
    """Defect: a search left out a visible page because its picture lies in an excluded folder.

    A protected name still takes its page along, so no reader learns whether that parent exists.
    """
    parent = f"{NOTES}/Withheld/{name}"
    child = _page("Probe", "Marmalade.", type="source", media_type="image", parent_media=parent)
    there = {f"{parent}.md": _page("Otter", "Withheld words.", type="source", media_type="image")}
    for label, files in (("missing", {}), ("existing", there)):
        pages = {**_filler(), PROBE: child, **files}
        vault = _materialize(tmp_path / label / "vault", pages, "external", "Notes/Withheld/**")
        answer = _text(_call(vault, _principal("external"), "find", query="marmalade"))
        assert (Path(PROBE).name in answer) is found, (label, answer[:300])


@pytest.mark.parametrize("hidden_by", ["excluded"], indirect=True)
@pytest.mark.parametrize("remembers", [True, False], ids=["with-a-deletion", "with-no-deletion"])
@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_vault_without_rules_tells_nothing_of_an_excluded_page(
    tmp_path: Path, audience: str, remembers: bool
) -> None:
    """The record of a deletion outlives the rule, and the reader then has a gate but no policy."""
    sealed = f"{NOTES}/Sealed/old.md"
    vaults = _twins(
        tmp_path,
        {**_filler(), PROBE: _probe(), sealed: _page("Old", "Gone soon.", type="insight")},
        WITHHELD,
        audience,
    )
    for vault in vaults.values():
        if remembers:
            _call(
                vault,
                owner_principal(),
                "manage_memory_file",
                operation="delete",
                path=sealed,
                confirm=True,
                force_orphan=True,
            )
        for part in ("scopes", "rules"):
            shutil.rmtree(vault / "Knowledge Base/_Governance" / part)
        assert bool(lifecycle.tombstoned_paths(vault)) is remembers and policy.load(vault).empty
    _ask(vaults, audience, "activate_context", turn="What does the probe page cite?")  # Builds the index of names.
    wrong = {label: error for label, (command, kwargs) in _READS.items()
             if (error := _wrong_read(vaults, audience, label, command, kwargs, told=()))}
    assert wrong == {}


@pytest.mark.parametrize("audience", AUDIENCES)
def test_the_history_of_a_visible_page_shows_no_hidden_predecessor(
    tmp_path: Path, audience: str
) -> None:
    link = f"[[Knowledge Base/Notes/Withheld/{NAME}]]"
    base = {
        **_filler(),
        PROBE: _page("Probe", "Marmalade notes.", type="insight", supersedes=f'"{link}"'),
    }
    hidden = {
        **WITHHELD,
        f"{WITHHELD_DIR}/{NAME}.md": _page(
            "Hidden Draft",
            "Withheld body text.",
            type="insight",
            status="superseded",
            superseded_by='"[[Knowledge Base/Notes/probe]]"',
        ),
    }
    vaults = _twins(tmp_path, base, hidden, audience)
    for kwargs in ({"query": "marmalade"}, {"query": "Hidden Draft"}, {"path": PROBE}):
        answers = _ask(vaults, audience, "review_memory", mode="evolution", **kwargs)
        _tells_nothing(_same(answers, kwargs), kwargs, ("quiet", "otter", "Withheld body"))


@pytest.mark.parametrize("audience", AUDIENCES)
def test_an_excerpt_cut_inside_a_reference_shows_no_part_of_it(tmp_path: Path, audience: str) -> None:
    """Two searches that cut one reference at its two ends must not give its two halves."""
    name = "cobalt-heron-ledger-for-the-northern-harbour"
    pages = {}
    for index, reference in enumerate((f"[[{name}]]", f"Knowledge Base/Notes/Withheld/{name}.md", f'<a href="Withheld/{name}">c</a>')):
        for pad in range(40, 121, 16):
            fill = ("word " * 40)[:pad]
            pages[f"{NOTES}/cut-{index}-{pad}.md"] = _page(
                f"Cut {index} {pad}", f"zebrafish {fill} {reference} {fill} marmoset", type="insight")
    # The corpus statistics that rank a search are of the whole vault, so a vault of a few pages can rank by one more.
    vaults = _twins(tmp_path, {**_filler(), **pages}, {f"{WITHHELD_DIR}/{name}.md": _page("Hidden", "Withheld.", type="insight")}, audience)

    pieces = tuple(name[at:at + 6] for at in range(len(name) - 5))
    for command in ("find", "ask_memory"):
        for query in ("zebrafish", "marmoset"):
            answer = _same(_ask(vaults, audience, command, query=query, limit=30), (command, query))
            _tells_nothing(answer, (command, query), pieces)
            assert query in _text(answer)


@pytest.mark.parametrize("audience", AUDIENCES)
def test_an_unquoted_frontmatter_link_reads_as_the_marker(tmp_path: Path, audience: str) -> None:
    text = "---\ntype: insight\nrelated: [[quiet-otter]]\nup: [[[quiet-otter]], [[lonely]]]\n---\n# Probe\n\nText.\n"
    vaults = _twins(tmp_path, {**_filler(), PROBE: text}, WITHHELD, audience)

    for command in ("read_memory", "get"):
        frontmatter = _same(_ask(vaults, audience, command, path=PROBE), command)["frontmatter"]
        assert frontmatter["related"] == [GONE]
        assert frontmatter["up"] == [GONE, [["lonely"]]] or frontmatter["up"] == [[GONE], [["lonely"]]]


@pytest.mark.parametrize("audience", AUDIENCES)
def test_an_identity_that_a_withheld_page_shares_still_names_the_visible_page(tmp_path: Path, audience: str) -> None:
    text = f"The plan is evermatter://memory/{_ID} for now."
    base = {**_filler(), PROBE: _page("Probe", text, type="insight"),
            f"{NOTES}/shared.md": _page("Shared", "Open text.", type="insight", exomem_id=_ID)}
    vaults = _twins(tmp_path, base, WITHHELD, audience)

    for command in ("read_memory", "get"):
        assert text in _same(_ask(vaults, audience, command, path=PROBE), command)["body"]


_ERRORS = {
    "find-mode-link": ("find", {"query": "probe", "mode": "[[quiet-otter]]"}),
    "find-mode-path": ("find", {"query": "probe", "mode": f"{WITHHELD_DIR}/quiet-otter.md"}),
    "find-mode-name": ("find", {"query": "probe", "mode": "quiet-otter.md"}),
    "ask-mode": ("ask_memory", {"query": "probe", "mode": "[[quiet-otter]]"}),
    "ask-mode-name": ("ask_memory", {"query": "probe", "mode": "quiet-otter.md"}),
    "remember-type": ("remember", {"content": "Text.", "title": "New", "note_type": "[[quiet-otter]]"}),
    "remember-type-name": ("remember", {"content": "Text.", "title": "New", "note_type": "quiet-otter.md"}),
    "remember-status": ("remember", {"content": "Text.", "title": "New", "note_type": "insight", "status": "[[quiet-otter]]"}),
    "remember-project": ("remember", {"content": "Text.", "title": "New", "note_type": "insight", "project": "quiet-otter.md"}),
    "read-path": ("read_memory", {"path": f"{WITHHELD_DIR}/quiet-otter.md"}),
    "read-name": ("read_memory", {"path": "quiet-otter"}),
}


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("audience", AUDIENCES)
def test_an_error_reads_the_same_whether_the_guess_is_withheld_or_absent(tmp_path: Path, audience: str) -> None:
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", "Text.", type="insight")}, WITHHELD, audience)

    for label, (command, kwargs) in _ERRORS.items():
        answer = _same({variant: _call(vault, _writer(audience), command, **kwargs) for variant, vault in vaults.items()}, label)
        assert "__error__" in answer or "path" in answer, (label, answer)
    # The caller's own path argument is echoed, so the error says what was not found.
    assert "quiet-otter" in _call(vaults["A"], _writer(audience), "read_memory", path=f"{WITHHELD_DIR}/quiet-otter.md")["message"]


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("audience", AUDIENCES)
def test_an_edit_answer_names_no_hidden_reference_of_the_stored_page(tmp_path: Path, audience: str) -> None:
    body = "The plan needle names [[quiet-otter]] and Knowledge Base/Notes/Withheld/quiet-otter.md here.\n\nLast line."
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", body, type="insight")}, WITHHELD, audience)

    def edit(vault: Path, old: str, new: str, **kwargs: Any) -> Any:
        return _call(vault, _writer(audience), "edit_memory", path=PROBE, why="Edit the probe.",
                     operation={"kind": "replace_string", "old_string": old, "new_string": new}, **kwargs)

    # "Notes/" stands only inside a hidden name, so this caller finds none.
    unmatched = _same({variant: edit(vault, "Notes/", "pin", validate_only=True) for variant, vault in vaults.items()})
    assert (unmatched["match_count"], unmatched["matches"]) == (0, [])
    for old in ("needle",):
        previews = {variant: edit(vault, old, "pin", validate_only=True) for variant, vault in vaults.items()}
        for preview in previews.values():
            # The transition and its hashes bind the time of the call.
            assert preview["semantic"].pop("transition_token")
            for name in [name for name in preview["semantic"] if name.endswith("_hash")]:
                del preview["semantic"][name]
        preview = _same(previews, old)
        assert preview["match_count"] == 1
        assert preview["matches"] == ["The plan needle names [unavailable] and [unavailable] here."]
        _tells_nothing(preview)
    commits = {variant: edit(vault, "Last line.", "Last line, with [[my-own-guess]].") for variant, vault in vaults.items()}
    for answer in commits.values():
        assert "__error__" not in answer, answer
        _tells_nothing(answer)
    mentions = {variant: (answer.get("capture_sweep") or answer).get("unpaged_mentions") for variant, answer in commits.items()}
    assert mentions["A"] == mentions["B"] == mentions["C"]
    assert b"[[quiet-otter]]" in page_bytes(vaults["A"], PROBE)


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_preview_refuses_the_overwrite_that_its_commit_refuses(tmp_path: Path, audience: str) -> None:
    body = f"A literal {GONE} stays.\n\nThe plan names [[quiet-otter]] here."
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", body, type="insight")}, WITHHELD, audience)

    for shown in (f"A literal {GONE} stays.\n\nThe plan names {GONE} here.", f"No literal.\n\nThe plan names {GONE} here."):
        for preview in (True, False):
            answers = {}
            for variant, vault in vaults.items():
                stored = _call(vault, _writer(audience), "read_memory", path=PROBE)["content_hash"]
                answers[variant] = _call(
                    vault, _writer(audience), "edit_memory", path=PROBE, why="Edit the probe.", validate_only=preview,
                    operation={"kind": "replace_body", "new_body": f"# Probe\n\n{shown}\n", "expected_hash": stored})
            assert "WRITE_REFUSED" in _same(answers, (shown, preview))["message"], (shown, preview)
    assert b"[[quiet-otter]]" in page_bytes(vaults["A"], PROBE)


@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_hidden_source_entry_reads_as_the_marker(tmp_path: Path, audience: str) -> None:
    """A list that silently loses an entry reads as complete, so writing it back would erase the owner's link."""
    page = _page("Probe", "Text.", type="insight", sources=["[[Notes/Withheld/quiet-otter]]", "[[Notes/lonely]]"])
    vaults = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, audience)

    for command in ("read_memory", "get"):
        frontmatter = _same(_ask(vaults, audience, command, path=PROBE), command)["frontmatter"]
        assert frontmatter["sources"] == [GONE, "[[Notes/lonely]]"]


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_writer_can_send_back_what_it_read_and_erases_no_entry(tmp_path: Path, audience: str) -> None:
    """Catches an entry that the read leaves out without a word: a hidden one, or one that the writer may see."""
    visible = ["[[Notes/lonely]]", "[[Notes/lonely|the label]]", "[[Knowledge Base/Notes/lonely]]", "[[lonely]]"]
    evidence = {"Notes/Withheld/quiet-otter.md": "why", "Notes/lonely.md": "why not", "scan": "Notes/lonely.md"}
    page = _page("Probe", "Text.", type="insight", sources=json.dumps(visible), superseded_by=json.dumps(visible),
                 evidence=json.dumps(evidence))
    vaults = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, audience)

    for command in ("read_memory", "get"):
        answer = _same({variant: _call(vault, _writer(audience), command, path=PROBE) for variant, vault in vaults.items()}, command)
        shown = answer["frontmatter"]
        assert (shown["sources"], shown["superseded_by"]) == (visible, visible), command
        assert shown["evidence"] == {GONE: "why", "Notes/lonely.md": "why not", "scan": "Notes/lonely.md"}, command
        _tells_nothing(answer, command)


#: Entries of a frontmatter list in which the caller may see everything, and entries that name the hidden page.
_VISIBLE_ENTRIES: tuple[Any, ...] = (
    "zebra", "node.js", "readme.md", "lonely.md", "Read README.md", "[[Notes/lonely]]", "[[lonely.md]]",
    "[[Notes/lonely]] (draft)", "[[Notes/lonely]], [[Notes/lonely|the label]]", "see [[Notes/lonely.md]]",
    "Knowledge Base/Notes/lonely.md", {"scan": "readme.md", "Notes/lonely.md": "why"},
)
_HIDDEN_ENTRIES: tuple[Any, ...] = (
    "[[quiet-otter]]", "[[Notes/Withheld/quiet-otter]] (draft)", "[[Notes/lonely]], [[Notes/Withheld/quiet-otter]]",
    "Notes/Withheld/quiet-otter.md", "../Notes/Withheld/quiet-otter.md", {"[[quiet-otter]]": "why"},
    {"scan": "Notes/Withheld/quiet-otter.md"}, ["[[quiet-otter]]"],
)


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("field", ["sources", "evidence", "tags", "steps"])
def test_no_read_leaves_an_entry_out_and_no_write_back_loses_one(tmp_path: Path, field: str) -> None:
    """The read and the write check must agree on what is hidden, whichever rule of the read hid it. Where they differ,
    a writer that adds one entry to the list that it read erases the owner's others."""
    # A reference field names pages, so there a page's file name that no page has is a hidden entry too.
    unanswered = ("readme.md", "Read README.md", {"scan": "readme.md", "Notes/lonely.md": "why"}) if field in ("sources", "evidence") else ()
    open_entries = [entry for entry in _VISIBLE_ENTRIES if entry not in unanswered]
    stored = [*open_entries, *_HIDDEN_ENTRIES, *unanswered]
    pages = {PROBE: _page("Probe", "Text.", type="insight", title="Probe", **{field: json.dumps(stored)}),
             f"{NOTES}/open.md": _page("Open", "Text.", type="insight", title="Open", **{field: json.dumps(open_entries)})}
    vaults = _twins(tmp_path, {**_filler(), **pages}, WITHHELD, "external")

    def write(path: str, value: Any, *, preview: bool) -> Any:
        operation = {"kind": "patch_frontmatter", "field": field, "value": value}
        return _call(vaults["A"], _writer("external"), "edit_memory", path=path, why="Add one entry.",
                     operation=operation, validate_only=preview)

    for command in ("read_memory", "get"):
        read = {variant: _call(vault, _writer("external"), command, path=PROBE) for variant, vault in vaults.items()}
        shown = _same(read, command)["frontmatter"][field]
        assert shown[:len(open_entries)] == open_entries, command
        assert len(shown) == len(stored) and all(GONE in _text(entry) for entry in shown[len(open_entries):]), (command, shown)
        _tells_nothing(shown, command)
    before = page_bytes(vaults["A"], PROBE)
    for preview in (True, False):
        for kept in (shown, shown[:len(open_entries) + 1], shown[-1:]):
            refused = write(PROBE, [*kept, "one more"], preview=preview)["message"]
            assert "WRITE_REFUSED" in refused or field == "sources" and "UNRESOLVED_SOURCE" in refused, (preview, kept, refused)
    assert page_bytes(vaults["A"], PROBE) == before

    shown = _call(vaults["A"], _writer("external"), "read_memory", path=f"{NOTES}/open.md")["frontmatter"][field]
    assert shown == open_entries
    if field != "sources":
        assert "__error__" not in (answer := write(f"{NOTES}/open.md", ["unavailable"], preview=True)), answer
    if field not in ("tags", "sources"):  # A write gives tags their one spelling, and `sources` names Sources only.
        answer = write(f"{NOTES}/open.md", [*shown, "one more"], preview=False)
        assert "__error__" not in answer, answer
        stored_page = page_bytes(vaults["A"], f"{NOTES}/open.md").decode()
        assert vault_module.parse_frontmatter(stored_page)[0][field] == [*open_entries, "one more"]


@pytest.mark.usefixtures("granted_writer")
def test_a_guess_in_the_frontmatter_reads_the_same_for_a_page_outside_the_managed_root(tmp_path: Path) -> None:
    """The writer puts paths that it guesses in its own page. `Journal` also holds a page that it may see."""
    guesses = ["Private/closed/plan.md", "Private/closed/plan", "Journal/closed/secret.md", "Journal/closed/secret",
               "[[Private/closed/plan]]", "Private/closed/scan.png", "Private/closed/plan.md#part", "Private/closed/plan.md|label"]
    fields = {"steps": guesses, "sources": guesses, "evidence": {guess: "why" for guess in guesses},
              "path": "Private/closed/plan.md", "source_path": "Journal/closed/secret",
              "nested": {"path": "Private/closed/plan", "rows": [{"path": "Journal/closed/secret.md"}]},
              "seen": {"path": "Journal/open.md", "source_path": "Journal/open.png", "code": "src/app.py", "rate": "3.5/4.5",
                       "steps": ["Compare the A/B results in report.pdf.", "Read and/or update the plan in docs/setup.md", "Journal/Alpha"]}}
    body = "Weigh this and/or that.\n\nSee setup.md"
    page = _page("Probe", body, type="insight", title="Probe", **{name: json.dumps(value) for name, value in fields.items()})
    hidden = {"Private/closed/plan.md": _SECRET, "Journal/closed/secret.md": _page("Secret", "Text.", type="insight"),
              "Private/closed/scan.png": "picture"}
    vaults = _twins(tmp_path, {**_filler(), PROBE: page, "Journal/open.md": _page("Open", "Text.", type="insight"),
                               "Journal/open.png": "picture"}, hidden,
                    "external", "**/closed/**")
    withheld = _call(vaults["A"], _writer("external"), "read_memory", path="Private/closed/plan.md")
    assert "__error__" in withheld and "__error__" not in _call(vaults["A"], owner_principal(), "read_memory", path="Private/closed/plan.md")

    for command in ("read_memory", "get"):
        read = {variant: _call(vault, _writer("external"), command, path=PROBE) for variant, vault in vaults.items()}
        shown = _same(read, command)["frontmatter"]
        assert shown.keys() >= fields.keys(), command
        # A whole path with a file ending reads as the marker wherever it starts. A text without one is a path only from a
        # folder that the caller sees, as in a body.
        texts = ["Private/closed/plan"]
        for field in ("steps", "sources", "evidence"):
            assert {text for text in guesses if text in shown[field]} == set(texts), (command, field)
        assert len(shown["steps"]) == len(shown["sources"]) == len(guesses), command
        assert shown["path"] == GONE and shown["nested"] == {"path": texts[0], "rows": [{"path": GONE}]}, command
        assert shown["seen"] == fields["seen"], command
        assert read["A"]["body"].rstrip().endswith(body), command


@pytest.mark.usefixtures("granted_writer")
def test_a_marker_that_the_page_holds_or_that_lost_its_quotes_pays_for_no_reference(tmp_path: Path) -> None:
    page = _page("Probe", "Text.", type="insight", title="Probe", superseded_by='"[[quiet-otter]]"', note=json.dumps(GONE),
                 origin='"Private/closed/plan[1].md"', evidence=json.dumps(["[[Notes/lonely]] Old Work/plan.md"]))
    vault = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, "external")["A"]
    link, note = 'superseded_by: "[[quiet-otter]]"', f"note: {json.dumps(GONE)}"
    assert link in page and note in page
    for written in (page.replace(link, f"superseded_by: {GONE}"),
                    page.replace(link, f"superseded_by: {json.dumps(GONE)}").replace(note, "note: calm"),
                    page.replace("Private/closed/plan[1].md", GONE).replace(note, "note: calm"),
                    page.replace("[[Notes/lonely]] Old Work/plan.md", GONE).replace(note, "note: calm")):
        assert written != page
        refused = _call(vault, _writer("external"), "manage_memory_file", path=PROBE, operation="create", overwrite=True, content=written)
        assert "WRITE_REFUSED" in refused["message"], written
    assert page_bytes(vault, PROBE).decode() == page


@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_visible_page_with_a_hidden_path_as_its_title_does_not_answer_for_that_path(tmp_path: Path, audience: str) -> None:
    """Catches a link in `.md` that shows because a visible page has the path that it spells as its title.

    The path stays hidden in each read, and no read tells whether a page is there.
    """
    hidden = f"Notes/Withheld/{NAME}.md"
    decoy = f"{NOTES}/decoy.md"
    link = f"[[{hidden}]]"
    pages = {
        decoy: _page("Decoy", "Decoy text.", type="insight", title=f'"{hidden}"'),
        PROBE: _page("Probe", f"Probe cites {link} here.\n\n- [decision] probe cites {link}\n\n## Relations\n\n- supports {link}",
                     type="insight", title="Probe", sources=json.dumps([link])),
    }
    vaults = _twins(tmp_path, {**_filler(), **pages}, {f"{WITHHELD_DIR}/{NAME}.md": _SECRET}, audience)
    reads = _READS | {
        "read-decoy": ("read_memory", {"path": decoy, "links": True, "units": True, "include_raw": True}),
        "find-decoy": ("find", {"query": "decoy text", "limit": 5, "pack": True}),
        "inbound-decoy": ("connect_memory", {"operation": "inbound-links", "path": decoy}),
        "graph-decoy": ("connect_memory", {"operation": "graph-context", "path": decoy, "depth": 2}),
    }
    _ask(vaults, audience, "activate_context", turn="What does the probe page cite?")  # Builds the index of names.
    wrong = {label: error for label, (command, kwargs) in reads.items()
             if (error := _wrong_read(vaults, audience, label, command, kwargs))}
    assert wrong == {}


@pytest.mark.parametrize("caller", [_principal, _writer])
def test_a_withheld_page_with_the_name_of_a_visible_one_changes_no_answer(
    tmp_path: Path, caller: Callable[[str], Any], request: pytest.FixtureRequest,
) -> None:
    """Catches a link that goes because a hidden page answers it too. A writer could then test a guessed name."""
    if caller is _writer:
        request.getfixturevalue("granted_writer")
    links = ["[[Harvest budget]]", "[[harvest-budget]]", "[[Notes/HARVEST-budget]]", "[[Notes/harvest-budget]]"]
    page = _page("Probe", "- [decision] probe cites [[Harvest budget]]", type="insight", title="Probe", **{
        name: json.dumps(links) for name in ("sources", "supersedes", "superseded_by", "evidence")})
    visible = {f"{NOTES}/harvest-budget.md": _page("Harvest budget", "Text.", type="insight", title="Harvest budget"), PROBE: page}
    twin = _page("Harvest budget", "Hidden text.", type="insight", title="Harvest budget")
    vaults = _twins(tmp_path, {**_filler(), **visible}, {
        f"{WITHHELD_DIR}/harvest-budget.md": twin, f"{WITHHELD_DIR}/budget.md": twin}, "external")

    for label in ("read_memory", "get", "find", "find-pack", "ask_memory", "ask-deep", "context", "inbound-links"):
        command, kwargs = _READS[label]
        answer = _same({variant: _call(vault, caller("external"), command, **kwargs) for variant, vault in vaults.items()}, label)
        if label in ("read_memory", "find-pack"):
            assert "[[Harvest budget]]" in _text(answer), label


_HIDDEN_PAGE, _HIDDEN_PATH = "[[Notes/Withheld/quiet-otter]]", "Withheld/quiet-otter.md"
#: Each frontmatter field that names other pages, whoever writes it, in the shape that a page holds it in.
_REFERENCE_FIELDS: dict[str, Any] = {
    "sources": [_HIDDEN_PAGE, "[[Notes/lonely]]"], "transcripts": [_HIDDEN_PATH, "[[Notes/lonely]]"],
    "transcripts_matched": [_HIDDEN_PAGE], "text_from": _HIDDEN_PAGE, "superseded_by": [_HIDDEN_PAGE],
    "supersedes": _HIDDEN_PATH, "duplicate_of": _HIDDEN_PATH, "ingested_into": [_HIDDEN_PAGE],
    "parent_media": "Knowledge Base/Notes/Withheld/quiet-otter.png",
}


def _marked(value: Any) -> Any:
    return [item if "lonely" in item else GONE for item in value] if isinstance(value, list) else GONE


@pytest.mark.parametrize("audience", AUDIENCES)
def test_every_reference_field_shows_the_marker_for_an_entry_that_no_visible_page_answers(tmp_path: Path, audience: str) -> None:
    fields = {"type": "source", "title": "Probe", **{name: json.dumps(value) for name, value in _REFERENCE_FIELDS.items()}}
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", "Text.", **fields)}, WITHHELD, audience)

    for command in ("read_memory", "get"):
        answer = _same(_ask(vaults, audience, command, path=PROBE), command)
        assert {name: answer["frontmatter"][name] for name in _REFERENCE_FIELDS} == {
            name: _marked(value) for name, value in _REFERENCE_FIELDS.items()}
        _tells_nothing(answer, command)
    for name in _REFERENCE_FIELDS:
        answer = _same(_ask(vaults, audience, "find", query="probe", filters={f"page.frontmatter:/{name}": {"$exists": True}}), name)
        assert PROBE in _text(answer), name


def test_a_filter_on_a_reference_field_compares_what_a_read_shows(tmp_path: Path) -> None:
    """The caller sees nothing in the page's top folder, so only the field says that the value is a path."""
    hidden, web = "Private/quiet-plan.md", "https://example.org/notes/readme.md"
    fields = {"supersedes": hidden, "duplicate_of": f"{hidden}#Part", "evidence": f"{{scan: {hidden}, site: {web}}}", "source": web, "superseded_by": f"[{hidden}|label]"}
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", "Text.", type="insight", title="Probe", **fields)}, {
        "Knowledge Base/Private/quiet-plan.md": _SECRET}, "external", "Private/**")

    def found(pointer: str, wanted: Any) -> bool:
        return PROBE in _text(_same(_ask(vaults, "external", "find", query="", filters={f"page.frontmatter:/{pointer}": wanted})))

    shown = _same(_ask(vaults, "external", "get", path=PROBE))["frontmatter"]
    assert {name: shown[name] for name in fields} == {
        "supersedes": GONE, "duplicate_of": GONE, "evidence": {"scan": GONE, "site": web}, "source": web, "superseded_by": [GONE]}
    for pointer in ("supersedes", "duplicate_of", "evidence/scan"):
        assert [found(pointer, {"$contains": piece}) for piece in ("quiet-", "Private", ".md", "[unavail")] == [False] * 3 + [True], pointer
        assert not found(pointer, {"$eq": hidden})
    assert found("source", {"$contains": "example.org/notes"}) and found("evidence/site", {"$eq": web})


def test_no_answer_repeats_a_hidden_entry_of_a_reference_field(tmp_path: Path) -> None:
    """An answer can give a field's entries without the link's brackets, or say that one resolves to no page."""
    private = "Private/quiet-plan.md"
    fields = {
        "supersedes": [_HIDDEN_PAGE, private], "superseded_by": ["[[quiet-otter]]", f"{private}#Part", "[[Notes/lonely]]"],
        "evidence": ["[[quiet-otter|the label]]", "[[ quiet-otter ]]", private, {"scan": private}, "quiet-otter.md"], "sources": ["[[quiet-otter]]", private, "[[Notes/lonely]]"],
    }
    page = _page("Probe", "- [decision] probe cites [[ quiet-otter ]]", type="insight", title="Probe", **{name: json.dumps(value) for name, value in fields.items()})
    # A link without quotes is a list in a list, which an answer can turn into text.
    unquoted = _page("Second", "- [decision] probe cites", type="insight", title="Second probe", **{
        name: "[[quiet-otter]]" for name in ("supersedes", "superseded_by", "evidence", "sources")})
    others = {f"{NOTES}/second-probe.md": unquoted}
    for name, entry in {"third-probe": [{"scan": private}], "fourth-probe": "quiet-otter.md#Part"}.items():
        others[f"{NOTES}/{name}.md"] = _page(name, "- [decision] probe cites", type="insight", title=name, **{
            field: json.dumps(entry) for field in ("supersedes", "superseded_by", "evidence")})
    # The key and a link that the caller may follow stand on one line, which an inbound-links answer quotes.
    others[f"{NOTES}/fifth-probe.md"] = _page("Fifth", "Other words.", type="insight", title="Fifth", **{
        field: json.dumps({key: "[[Notes/lonely]]"}) for field, key in {
            "supersedes": private, "superseded_by": "quiet-otter.md", "evidence": f"{private}#Part"}.items()})
    vaults = _twins(tmp_path, {**_filler(), PROBE: page, **others}, {
        **WITHHELD, "Knowledge Base/Private/quiet-plan.md": _SECRET}, "external", "Notes/Withheld/**,Private/**")

    _ask(vaults, "external", "activate_context", turn="What does the probe page cite?")  # Builds the index of names.
    reads = {**_READS, **{f"context-{path}": ("connect_memory", {"operation": "context", "path": path}) for path in others},
             **{f"read-{path}": ("read_memory", {"path": path}) for path in others},
             "attention": ("review_memory", {"mode": "attention"}),
             "attention-chains": ("review_memory", {"mode": "attention", "categories": ["supersession_integrity"]})}
    wrong = {label: error for label, (command, kwargs) in reads.items()
             if (error := _wrong_read(vaults, "external", label, command, kwargs, (*_TOLD, "Private")))}
    assert wrong == {}
    context = _call(vaults["A"], _principal("external"), "connect_memory", operation="context", path=PROBE)
    assert [context["supersession"][0][name] for name in ("supersedes", "superseded_by")] == [
        [GONE], [GONE, "Notes/lonely"]]  # One mark for every hidden entry: their number would tell how many pages there are.
    report = _text(_call(vaults["B"], owner_principal(), "review_memory", mode="attention", categories=["supersession_integrity"]))
    assert "does not resolve to a page" in report.replace("\\n", " "), "the owner keeps the report"


def test_a_hidden_link_changes_no_other_words_of_its_page(tmp_path: Path) -> None:
    """Catches a second pass over a marked body that reads the end of a line as the cut of an excerpt."""
    kept = "Read Notes/lonely and the tide table"
    page = _page("Probe", f"{kept}\n\nSee [[quiet-otter]] too.", type="insight", title="Probe")
    vaults = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, "external")
    for command, kwargs in (("read_memory", {"path": PROBE}), ("get", {"path": PROBE}), ("fetch", {"id": PROBE})):
        shown = _text(_same(_ask(vaults, "external", command, **kwargs), command))
        assert kept in shown and GONE in shown, command


def test_a_vault_without_a_policy_shows_a_reference_field_as_stored(tmp_path: Path) -> None:
    """Catches a read that fails for a caller with less than the owner's rights where nothing is withheld."""
    root = tmp_path / "open"
    fields = {"supersedes": "Private/quiet-plan.md", "evidence": json.dumps([_HIDDEN_PAGE, "Private/quiet-plan.md#Part"])}
    for path, text in {**_filler(), PROBE: _page("Probe", "Text.", type="insight", title="Probe", **fields)}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    shown = _call(root, _principal("external"), "read_memory", path=PROBE)["frontmatter"]
    assert [shown[name] for name in fields] == ["Private/quiet-plan.md", [_HIDDEN_PAGE, "Private/quiet-plan.md#Part"]]
    assert "Private/quiet-plan.md" in _text(_call(root, _principal("external"), "connect_memory", operation="context", path=PROBE))


@pytest.mark.timeout(900)
@pytest.mark.usefixtures("granted_writer")
def test_no_hidden_entry_of_a_reference_field_is_erased_unseen(tmp_path: Path) -> None:
    """A list with a path and a single link. What a read gives does not go back over the entry."""
    held = {name: _REFERENCE_FIELDS[name] for name in ("transcripts", "text_from")}
    page = _page("Probe", "Open words.", type="insight", title="Probe", **{name: json.dumps(value) for name, value in held.items()})
    vaults = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, AUDIENCES[0])

    def write(command: str, **asked: Any) -> dict[str, Any]:
        return {variant: _call(vault, _writer(AUDIENCES[0]), command, path=PROBE, **asked) for variant, vault in vaults.items()}

    read = _same(write("read_memory", include_raw=True))
    assert "content" not in read
    asked = [("manage_memory_file", {"operation": "create", "overwrite": True, "content": page.replace(
        f"{name}: {json.dumps(value)}", f"{name}: {json.dumps(read['frontmatter'][name])}")}) for name, value in held.items()]
    asked += [("edit_memory", {"why": "Correct it.", "validate_only": preview, "operation": {
        "kind": "patch_frontmatter", "field": name, "value": read["frontmatter"][name]}})
        for name, preview in (("transcripts", False), ("transcripts", True), ("text_from", False))]
    for command, given in asked:
        refused = _same(write(command, **given), given)
        assert "this text puts" in _text(refused) and "quiet" not in _text(refused), (given, refused)
    assert {page_bytes(vault, PROBE).decode() for vault in vaults.values()} == {page}

    # An edit of other words keeps every entry.
    kept = write("edit_memory", why="Correct it.", operation={"kind": "replace_string", "old_string": "Open", "new_string": "Calm"})
    for variant, vault in vaults.items():
        assert "__error__" not in kept[variant], kept[variant]
        after = page_bytes(vault, PROBE).decode()
        assert "Calm words" in after and after.count("quiet-otter") == page.count("quiet-otter")


#: Each command that takes a path that may not be there, with the guess in its path argument.
_GUESSED = {
    "browse_memory": {"path": WITHHELD_DIR},
    "browse-file": {"path": f"{WITHHELD_DIR}/lonely-guess"},
    "transfer_artifact": {"operation": "download", "artifacts": [f"{WITHHELD_DIR}/quiet-otter.md", f"{NOTES}/lonely.md"]},
    "transfer-name": {"operation": "download", "artifacts": ["quiet-otter.md"]},
    "graph_context": {"path": f"{WITHHELD_DIR}/quiet-otter.md"},
    "connect_memory": {"operation": "context", "path": f"{WITHHELD_DIR}/quiet-otter.md"},
    "connect-links": {"operation": "inbound-links", "path": f"{WITHHELD_DIR}/quiet-otter.md"},
    "connect-suggest": {"operation": "suggest-links", "path": f"{WITHHELD_DIR}/quiet-otter.md"},
    "find": {"query": "probe", "scope": "Notes/Withheld"},
    "overview": {"path": WITHHELD_DIR},
}
#: A page answers to its stored id without a scheme, and to the head of its short id.
_BARE_IDS = (_ID, page_ids.id_head(_ID, ""))
for _guess in _BARE_IDS:
    _GUESSED[f"read_memory {_guess}"] = {"path": _guess}
    _GUESSED[f"connect_memory {_guess}"] = {"operation": "context", "path": _guess}
#: A bare name and a title name a page without its folder.
for _guess in ("quiet-otter", "quiet-otter.md", "Withheld/quiet-otter", "Hidden Draft"):
    _GUESSED[f"read_memory {_guess}"] = {"path": _guess}
_COMMANDS = {"browse-file": "browse_memory", "transfer-name": "transfer_artifact",
             "connect-links": "connect_memory", "connect-suggest": "connect_memory"}


@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_guessed_path_argument_answers_the_same_whether_the_page_is_withheld_or_absent(tmp_path: Path, audience: str) -> None:
    vaults = _twins(tmp_path, {**_filler(), PROBE: _probe()}, WITHHELD, audience)

    wrong = {}
    for label, kwargs in _GUESSED.items():
        answers = _ask(vaults, audience, _COMMANDS.get(label, label.partition(" ")[0]), **kwargs)
        try:
            _same(answers, label)
        except AssertionError as error:
            wrong[label] = str(error)[:900]
    assert wrong == {}
    # The caller knows what it sent, so the refused page is named, not marked.
    sent = _ask(vaults, audience, "transfer_artifact", **_GUESSED["transfer_artifact"])["B"]
    assert sent["artifacts"][0]["page"] == f"{WITHHELD_DIR}/quiet-otter.md"
    assert f"{WITHHELD_DIR}/quiet-otter.md" in sent["outcome"]


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("audience", AUDIENCES)
def test_an_edit_by_the_bare_id_of_a_withheld_page_answers_as_for_an_absent_page(tmp_path: Path, audience: str) -> None:
    vaults = _twins(tmp_path, _filler(), WITHHELD, audience)

    for guess in _BARE_IDS:
        for preview in (True, False):
            refused = _same({variant: _call(
                vault, _writer(audience), "edit_memory", path=guess, why="Edit the page.", validate_only=preview,
                operation={"kind": "replace_string", "old_string": "Withheld", "new_string": "Other"},
            ) for variant, vault in vaults.items()}, guess)
            assert "NOT_FOUND" in _text(refused), refused
            _tells_nothing(refused, guess, ("quiet", "otter", "Hidden Draft"))
    assert b"Withheld body text on" in page_bytes(vaults["A"], f"{WITHHELD_DIR}/{NAME}.md")


@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_path_that_one_vault_holds_answers_the_same_in_the_vault_that_does_not(tmp_path: Path, audience: str) -> None:
    """The guess is a page, a picture or a folder that exists only in A, asked of each command that looks at a path."""
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", "Text.", type="insight")}, WITHHELD, audience)

    wrong = {}
    for path in (f"{WITHHELD_DIR}/{NAME}.md", f"{WITHHELD_DIR}/{NAME}.png", WITHHELD_DIR):
        asked = [("browse_memory", {"path": path, "mode": mode}) for mode in ("overview", "list")]
        asked += [("overview", {"path": path}), ("list_directory", {"path": path}), ("read_media", {"path": path})]
        for operation in ("status", "process", "retry", "reprocess"):
            asked.append(("process_media", {"path": path, "operation": operation}))
            if operation != "status":  # It takes one path.
                asked.append(("process_media", {"paths": [path], "operation": operation}))
        for command, kwargs in asked:
            answers = _ask(vaults, audience, command, **kwargs)
            for answer in answers.values():  # Each refusal has a request id of its own.
                answer["message"] = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}|[0-9a-f]{16,}", "<id>", answer.get("message", ""))
            try:
                answer = _same(answers)
                assert "NOT_FOUND" in answer["message"] or (kwargs.get("operation") == "status" and answer["results"] == [])
            except (AssertionError, KeyError):
                wrong[(command, *kwargs.values())] = {variant: _text(answer)[:300] for variant, answer in answers.items()}
    assert wrong == {}


@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_title_that_is_added_after_the_dispatcher_reads_as_the_marker(tmp_path: Path, audience: str) -> None:
    """An MCP reply gets its page titles from the stored page, after the gate has judged the reply."""
    page = "---\ntype: insight\n---\n# Probe of [[quiet-otter]]\n\nText.\n"
    vaults = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, audience)

    def named(vault: Path, who: Any) -> list[Any]:
        replies = ({"path": PROBE, "user_summary": f"Saved {PROBE}."}, {"candidates": [{"path": PROBE}]}, {"hits": [{"path": PROBE}]})
        with request_scope(who):
            return [page_names.name_released_reply(vault, dict(reply)) for reply in replies]

    reply = _same({variant: named(vault, _principal(audience)) for variant, vault in vaults.items()})
    _tells_nothing(reply)
    assert reply[0]["title"] == f"Probe of {GONE}" and reply[0]["user_summary"] == f"Saved Probe of {GONE}."
    assert named(vaults["A"], owner_principal(surface="mcp"))[0]["title"] == "Probe of [[quiet-otter]]"


#: What the product writes in its own answers: a contract's examples, a starter folder and a route to call.
_SHIPPED = {
    "bootstrap": {}, "record_memory": {"action": "describe"}, "plan_memory": {"action": "inspect"},
    "adopt_vault": {"path": NOTES, "mode": "scan-only"},
}


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The texts are the same for both.
def test_the_products_own_examples_and_suggestions_stay_as_written(tmp_path: Path) -> None:
    """A restricted caller fills in these paths. A marker in their place gives it a call that cannot work."""
    vaults = _twins(tmp_path, {**_filler(), f"{NOTES}/seen.md": _page("Seen", "Text.", type="insight")}, WITHHELD, "external")
    for command, kwargs in _SHIPPED.items():
        answers = _ask(vaults, "external", command, **kwargs)
        assert "__error__" not in answers["B"], (command, answers["B"])
        assert GONE not in _text(answers["B"]), command


@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_bare_file_name_is_a_reference_in_a_text_that_the_operation_wrote(tmp_path: Path, audience: str) -> None:
    """An error names files of the vault. A page's prose keeps such a word, whether or not a withheld file has it."""
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", "See quiet-otter.md today.", type="insight")},
                    WITHHELD, audience)

    def error(message: str, **request: Any) -> str:
        given = {}
        for variant, vault in vaults.items():
            with request_scope(_principal(audience)):
                given[variant] = str(egress.postfilter_error("find", OpError("INVALID", message), vault, request_kwargs=request))
        return _same(given, message)

    assert error("could not read quiet-otter.md or quiet-otter.png") == f"INVALID: could not read {GONE} or {GONE}"
    assert error("skipped quiet-otter.docx, quiet-otter.yaml") == f"INVALID: skipped {GONE}, {GONE}"
    # The caller's own word, a visible page and a field of the request stay.
    kept = "quiet-otter.md, lonely.md, SKILL.md and query.limit are not a mode"
    assert error(kept, mode="quiet-otter.md") == f"INVALID: {kept}"
    # A folder names the file, so the text cannot repeat its name.
    named = f"{WITHHELD_DIR}/{SPACED}.md is open; close {SPACED}.md"
    assert error(named) == f"INVALID: {GONE} is open; close {GONE}"

    body = _same(_ask(vaults, audience, "read_memory", path=PROBE))["body"]
    assert "See quiet-otter.md today." in body


def _cuts(form: str, *, least: int = 5) -> list[str]:
    """`form` cut at each place inside the hidden name, after at least `least` of its letters."""
    name = next((name for name in (NAME, SPACED, "Hidden Draft", _ID) if name in form), None)
    assert name is not None, form
    at = form.index(name)
    return [form[: at + size] for size in range(least, len(name))]


#: Any four letters in a row of a hidden name tell it.
_PIECES = tuple({name[at:at + 4] for name in (NAME, SPACED, "Hidden Draft") for at in range(len(name) - 3)}
                - {"tter"})  # A part of every `evermatter://` reference too.
_VAULT_REF = "evermatter://vault/Knowledge%20Base/Notes/probe.md"


def _cut_answer(pieces: list[str]) -> dict[str, Any]:
    """Each piece as an answer can give it: beside its page, beside only a reference to it, and beside nothing."""
    return {
        "by_path": [{"path": PROBE, "excerpt": f"It cites {piece}"} for piece in pieces],
        "by_ref": [{"ref": _VAULT_REF, "snippet": f"It cites {piece}…"} for piece in pieces],
        "alone": [f"It cites {piece}…" for piece in pieces],
        "links": [f"It cites {piece}" for piece in pieces if "[[" in piece or ("](" in piece and "/" in piece)],
    }


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The gate is one code path for both.
def test_a_reference_that_a_cut_ends_shows_no_part_of_its_name(tmp_path: Path) -> None:
    """Every form, cut at every place inside the name. The page is the text that the pieces come from."""
    forms = [form for form in _forms() if not form.startswith(("[r]", "<"))]
    page = _page("Probe", "\n\n".join(f"It cites {form}" for form in _forms()), type="insight")
    vaults = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, "external")

    for form in forms:
        given = {}
        for variant, vault in vaults.items():
            with request_scope(_principal("external")):
                given[variant] = egress.postfilter("read_memory", _cut_answer(_cuts(form)), vault)
        _tells_nothing(_same(given, form), form, _PIECES)
    # The end of a link tells the name as its start does. A cut can fall between the two brackets that open it.
    tails = [f"{NAME[size:]}]] is next." for size in range(1, 6)]
    tails += [f"[{NAME}]] is next.", f" [{NAME}|a [x] b]] is next.", f"[{NAME}", f"[{NAME[:7]}… is next."]
    for tail in tails:
        with request_scope(_principal("external")):
            _tells_nothing(egress.postfilter("read_memory", {"text": tail, "cut": f"…{tail}"}, vaults["A"]), tail, _PIECES)
    # One bracket that opens no link stays.
    kept = ["[label](https://example.org) is next.", "[ ] open the door", "[1, [2]] is a list", "[Loading...] wait"]
    with request_scope(_principal("external")):
        assert egress.postfilter("read_memory", {"text": kept}, vaults["A"])["text"] == kept


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The gate is one code path for both.
def test_a_text_that_the_gate_does_not_walk_holds_no_reference(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stored text without a reference mark skips the gate. Each spelling must read the same with and without that."""
    vault = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", "Body.", type="insight")}, WITHHELD, "external")["A"]
    forms = [*_forms(), NAME, SPACED, "Hidden Draft", _ID, f"{NAME}.md"]
    spelled = [spelling for form in forms for spelling in (
        form, quote(form, safe=""), quote(form, safe="").lower(), quote(form), form.replace("/", "%2F"),
        form.replace("/", "%2f"), form.replace("/", "%252F"), html.escape(form), form.replace("[", "&#91;"))]
    texts = [text for spelling in spelled for cut in (spelling, spelling[:-3], spelling[3:])
             for text in (cut, f"It cites {cut} here.", f"It cites {cut}\u2026")]

    def read() -> list[str]:
        with request_scope(_principal("external")):
            by_view = egress.stored_values_by_view(vault)
            assert by_view is not None
            return [by_view([text])[0] for text in texts]

    short = read()
    monkeypatch.setattr(egress._ArtifactReferenceGate, "_may_name", lambda self, text: True)

    assert {text: (one, whole) for text, one, whole in zip(texts, short, read(), strict=True) if one != whole} == {}


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The gate is one code path for both.
def test_an_encoded_path_of_a_visible_page_stays(tmp_path: Path) -> None:
    vault = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", "Body.", type="insight")}, WITHHELD, "external")["A"]
    kept = [f"It cites {spelling} here." for spelling in (
        quote(PROBE, safe=""), quote(PROBE), PROBE.replace("/", "%2F"), "either%2For", "a 50%2Foff-peak rate",
        PROBE.replace("/", "%5C"), PROBE.replace("/", "&#47;"), "%5B%5Bprobe%5D%5D", "&#91;&#91;probe&#93;&#93;",
        r"\[\[probe\]\]", r"a \[list\] of 5 \* 3 &amp; 4")]

    with request_scope(_principal("external")):
        assert [egress.text_by_view(vault, text) for text in kept] == kept


#: A text with paths, and how a restricted caller reads it.
_PATHS = {
    "It cites Notes/Old Work/plan.md now.": f"It cites {GONE} now.",
    "It cites Knowledge Base/Notes/Withheld/north, south.md now.": f"It cites {GONE} now.",
    "It cites Notes/Withheld/what's next.md, and more.": f"It cites {GONE}, and more.",
    "It cites Knowledge Base/(draft) north & south.md now.": f"It cites {GONE} now.",
    "It cites **Notes/Withheld/a+b (c).md** now.": f"It cites **{GONE}** now.",
    "It cites `Notes/Withheld/a, b.md` and plan.md.": f"It cites `{GONE}` and plan.md.",
    "It cites Harbour Log/a, b.md now.": f"It cites {GONE} now.",
    "It cites Notes/gone.md and Notes/lonely.md here.": f"It cites {GONE} and Notes/lonely.md here.",
    "It cites Notes/lonely.md and Notes/gone, too.md here.": f"It cites Notes/lonely.md and {GONE} here.",
    "It cites Notes/north, south's plan.md and plan.md.": "It cites Notes/north, south's plan.md and plan.md.",
    "It cites Harbour Log/day 1, north.md now.": "It cites Harbour Log/day 1, north.md now.",
    "It cites Notes/gone.md, see file:///tmp/a.txt for it.": f"It cites {GONE}, see file:///tmp/a.txt for it.",
    "It cites Notes/gone.md and\nfile:///tmp/a.txt too.": f"It cites {GONE} and\nfile:///tmp/a.txt too.",
    "It cites Elsewhere/Old Work/plan.md now.": "It cites Elsewhere/Old Work/plan.md now.",
    "It cites Notes/Withheld/gone, and more words.": f"It cites {GONE}, and more words.",
    "It cites `Notes/Old Work/plan` and `Notes/north, south's plan`.": f"It cites `{GONE}` and `Notes/north, south's plan`.",
    "It cites Notes/Old Work/plan now.": "It cites Notes/Old Work/plan now.",
    "It cites %255B%255Bgone%255D%255D now.": "It cites %255B%255Bgone%255D%255D now.",
    "It files them in Notes/ and plan.md is done.": "It files them in Notes/ and plan.md is done.",
    "It is either/or, and plan.md says so.": "It is either/or, and plan.md says so.",
    # The visible start of a path stays: a page without its ending or a folder. A hidden page can have the longer name.
    "It cites Notes/lonely and plan.md here.": f"It cites Notes/lonely {GONE} here.",
    "It cites Knowledge Base/Notes/lonely and plan.md here.": f"It cites Knowledge Base/Notes/lonely {GONE} here.",
    "It cites Notes/north, south's plan and plan.md here.": f"It cites Notes/north, south's plan {GONE} here.",
    "It cites Notes/lonely, and plan.md here.": f"It cites Notes/lonely{GONE} here.",
    "It cites Notes/lonely. Then plan.md here.": f"It cites Notes/lonely{GONE} here.",
    "It cites Notes/lonely.md and plan.md here.": "It cites Notes/lonely.md and plan.md here.",
    "It cites `Notes/lonely.md and plan.md` here.": "It cites `Notes/lonely.md and plan.md` here.",
    "It cites `Notes/lonely and plan.md` here.": f"It cites `Notes/lonely {GONE}` here.",
    "It cites `Notes/lonely` and plan.md here.": "It cites `Notes/lonely` and plan.md here.",
    # A link, a bracket, a quote or a code span ends the path in it, also a hidden one.
    "It cites [[Notes/Withheld/gone]] and plan.md here.": f"It cites {GONE} and plan.md here.",
    "It cites [[Withheld/gone|the label]] and Notes/lonely.md here.": f"It cites {GONE} and Notes/lonely.md here.",
    "It cites (Notes/Withheld/gone) and plan.md here.": f"It cites ({GONE}) and plan.md here.",
    "It cites (see Notes/Withheld/gone thing) and plan.md here.": f"It cites (see {GONE}) and plan.md here.",
    "It cites (Notes/Withheld/north (old) plan.md) and plan.md here.": f"It cites ({GONE}) and plan.md here.",
    "It cites <Notes/Withheld/gone> and plan.md here.": f"It cites <{GONE}> and plan.md here.",
    'It cites "Notes/Withheld/gone" and plan.md here.': f'It cites "{GONE}" and plan.md here.',
    "It cites 'Notes/Withheld/north's plan.md' and plan.md here.": f"It cites '{GONE}' and plan.md here.",
    "It cites \u201cNotes/Withheld/gone\u201d and plan.md here.": f"It cites \u201c{GONE}\u201d and plan.md here.",
    "It cites `Notes/Withheld/gone` and plan.md here.": f"It cites `{GONE}` and plan.md here.",
    "It cites `cat Notes/Withheld/gone` and plan.md here.": f"It cites `cat {GONE}` and plan.md here.",
    "It cites Notes/Withheld/gone and plan.md here.": f"It cites {GONE} here.",
    "It cites `cat Notes/lonely` and plan.md here.": "It cites `cat Notes/lonely` and plan.md here.",
    "It cites (see Notes/lonely) and plan.md here.": "It cites (see Notes/lonely) and plan.md here.",
    "It cites Notes/lonely) and plan.md here.": f"It cites Notes/lonely{GONE} here.",
    'It cites "Notes/lonely" and plan.md here.': 'It cites "Notes/lonely" and plan.md here.',
    "It's in **Notes/lonely** and plan.md here.": "It's in **Notes/lonely** and plan.md here.",
    "It cites Notes%2Flonely and plan.md here.": f"It cites Notes%2Flonely {GONE} here.",
    "It cites Notes/l%6Fnely and plan.md here.": f"It cites Notes/l%6Fnely {GONE} here.",
    "It cites Notes/lonely%20and%20plan.md here.": f"It cites {GONE} here.",
    "It cites Notes/Quay and plan.md here.": f"It cites Notes/Quay {GONE} here.",
    "It cites Knowledge Base/Notes/Quay and plan.md here.": f"It cites Knowledge Base/Notes/Quay {GONE} here.",
    "It cites `Notes/Quay and plan.md` here.": f"It cites `Notes/Quay {GONE}` here.",
    "It cites Harbour Log/East Quay and plan.md here.": f"It cites Harbour Log/East Quay {GONE} here.",
    "It cites Harbour Log/East Quay/ and plan.md here.": "It cites Harbour Log/East Quay/ and plan.md here.",
    "It cites Harbour Log/East Quay/gone plan.md here.": f"It cites {GONE} here.",
    "It cites Notes/lonely and plan.md, so and plan.md goes.": f"It cites Notes/lonely {GONE}, so and plan.md goes.",
    "It cites Notes/lonely and plan.md, not lonely and plan.md.": f"It cites Notes/lonely {GONE}, not {GONE}.",
    # The cut of a text whose page is not known ends a path as a file ending does.
    "It cites Notes/Withheld & quiet\u2026": f"It cites {GONE}\u2026",
    "It cites Notes/gone, too... ": f"It cites {GONE}... ",
    "It cites Notes/gone, too \u2026 and more.": f"It cites {GONE} \u2026 and more.",
    "It cites Notes/lonely and more\u2026": f"It cites Notes/lonely {GONE}\u2026",
    "It cites Notes/lonely\u2026": "It cites Notes/lonely\u2026",
    "It cites Notes/lonely.md and more\u2026": "It cites Notes/lonely.md and more\u2026",
    "It files them in Notes/ and more\u2026": "It files them in Notes/ and more\u2026",
    "It files them in Notes/\u2026": "It files them in Notes/\u2026",
    "It is either/or, and more\u2026": "It is either/or, and more\u2026",
}


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The gate is one code path for both.
def test_a_path_in_prose_goes_whole_up_to_its_file_ending(tmp_path: Path) -> None:
    pages = {f"{NOTES}/north, south's plan.md": _page("Plan", "Body."), "Harbour Log/day 1, north.md": _page("Day", "Body."),
             f"{NOTES}/Quay/crane.md": _page("Crane", "Body."), "Harbour Log/East Quay/crane.md": _page("Crane", "Body.")}
    vaults = _twins(tmp_path, {**_filler(), **pages}, {
        f"{NOTES}/Old Work/plan.md": _SECRET, f"{WITHHELD_DIR}/north, south.md": _SECRET,
        f"{NOTES}/lonely and plan.md": _SECRET}, "external", "Notes/Withheld/**,Notes/Old Work/**,Notes/lonely and *")

    for vault in vaults.values():
        with request_scope(_principal("external")):
            assert {text: egress.text_by_view(vault, text) for text in _PATHS} == _PATHS
            fields = {"frontmatter": {"summary": list(_PATHS)}}
            assert egress.postfilter("read_memory", fields, vault)["frontmatter"]["summary"] == list(_PATHS.values())


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The gate is one code path for both.
def test_an_excerpt_takes_its_pages_decision_and_a_cut_alone_ends_a_path(tmp_path: Path) -> None:
    text = "It cites Notes/lonely and the tide table of the bay."
    ended = "It cites Notes/lonely and waits\u2026"
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", f"{text}\n\n{ended}", type="insight")}, WITHHELD, "external")

    cut = f"{text[:36]}\u2026"
    for vault in vaults.values():
        with request_scope(_principal("external")):
            known = egress.postfilter("read_memory", {"hits": [{"path": PROBE, "excerpt": cut}]}, vault)
            alone = egress.postfilter("read_memory", {"hits": [{"excerpt": cut}]}, vault)
        assert known["hits"][0]["excerpt"] == cut
        assert ended in _call(vault, _principal("external"), "read_memory", path=PROBE)["body"]
        assert alone["hits"][0]["excerpt"] == f"It cites Notes/lonely {GONE}\u2026"


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)
def test_a_folder_that_does_not_exist_costs_no_walk_of_the_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _twins(tmp_path, _filler(), WITHHELD, "external")["A"]
    built, asked = [], []
    tree, below = egress._ArtifactReferenceGate._folder_tree, egress._ArtifactReferenceGate._below
    monkeypatch.setattr(egress._ArtifactReferenceGate, "_folder_tree", lambda self: (built.append(id(self._tree)), tree(self))[1])
    monkeypatch.setattr(egress._ArtifactReferenceGate, "_below", lambda self, folder: iter(asked.extend(found := list(below(self, folder))) or found))

    with request_scope(_principal("external")):
        egress.text_by_view(vault, " ".join(f"gone{index}/other/plan.md" for index in range(200)))

    assert asked == []
    assert len(set(built)) == 2  # Empty before the first folder, and the same lists for all others.


@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_graph_answer_counts_a_withheld_target_as_an_absent_one(tmp_path: Path, audience: str) -> None:
    link = "[[Notes/Withheld/quiet-otter.md|x]]"
    probe = _page("Probe", f"- [decision] a {link}\n- [decision] b [[Notes/lonely]]\n\n## Relations\n\n"
                           f"- relates_to {link}\n- no_such_relation {link}\n- supports [[quiet-otter]]", type="insight")
    vaults = _twins(tmp_path, {**_filler(), PROBE: probe}, WITHHELD, audience)

    for asked in ({}, {"depth": 2}, {"max_nodes": 4}, {"max_nodes": 5}, {"max_edges": 2}, {"max_edges": 3}):
        given = _same(_ask(vaults, audience, "graph_context", path=PROBE, **asked), asked)
        assert len(given["seeds"]) == 3, asked  # The page and its two units.
        _tells_nothing(given, asked)


_TALK = "Knowledge Base/Sources/Talks/talk.md"
_LINK, _PATH = "[[Withheld/quiet-otter]]", "Knowledge Base/Notes/Withheld/quiet-otter.md"


def _long_source() -> tuple[dict[str, str], str]:
    """A Source whose text goes on in hidden part pages, and that text. A link and a path each lie across two parts."""
    prose = "The harbour ledger lists every boat of the bay. " * 40
    parts = [f"Opening words of Notes/Withheld/gone, and then the rest.\n\n{prose}It cites {_LINK[:16]}",
             f"{_LINK[16:]} at the end.\n\n{prose}The cormorant cites {_PATH} now and {_LINK} today.\n\n{prose}See {_PATH[:35]}",
             f"{_PATH[35:]} once more.\n\n{prose}"]
    fields = {"type": "source", "source_type": "talk", "extraction_parts": len(parts), "next_part": ".talk.parts/part-02.md"}
    notes = f"<!-- exomem:sidecar-preserved-notes -->\n## Preserved notes\n\nThe notes cite {_LINK} and {_PATH}."
    pages = {_TALK: _page("Talk", f"## Extracted text\n\n{parts[0]}\n\n{notes}", **fields)}
    for number, text in enumerate(parts[1:], 2):
        pages[f"Knowledge Base/Sources/Talks/.talk.parts/part-{number:02d}.md"] = extraction_parts.render_part(
            artifact_name="talk", source_name="talk.md", inherited=fields, number=number, total=len(parts), text=text,
            next_link=f"part-{number + 1:02d}.md" if number < len(parts) else None,
            exomem_id=f"6f1f3a52-3c55-4d0b-9a53-0c4f6b0f7b{number:02d}", date_iso="2026-01-02")
    return pages, "".join(parts)


@pytest.mark.parametrize("audience", AUDIENCES)
def test_no_offset_and_no_passage_of_a_long_source_shows_a_part_of_a_name(tmp_path: Path, audience: str) -> None:
    """The text of a long Source goes on in part pages, and the caller says where a window of it starts."""
    pages, whole = _long_source()
    vaults = _twins(tmp_path, {**_filler(), **pages}, WITHHELD, audience)
    told = (*_TOLD, *_PIECES)

    places = sorted({at + step for form in (_LINK, _PATH) for match in re.finditer(re.escape(form), whole)
                     for at in (match.start(),) for step in range(-2, len(form) + 3, 5)})
    assert len(places) > 25
    for offset in (0, *places):
        given = _same(_ask(vaults, audience, "read_memory", path=_TALK, offset=offset), offset)
        _tells_nothing(given["body"], (offset, whole[offset:offset + 30]), told)
        assert given["window"]["offset"] == offset
        assert given.get("notes") == (None if offset else f"The notes cite {GONE} and {GONE}.")
    # Positions count the stored text, so a walk still ends at its end.
    offset, read = 0, []
    while offset is not None:
        window = _same(_ask(vaults, audience, "read_memory", path=_TALK, offset=offset))
        read.append(window["body"])
        offset = window["window"]["next_offset"]
    assert "".join(read).count(GONE) == 7 and "The cormorant cites [unavailable] now and [unavailable] today." in read[1]
    with request_scope(owner_principal()):
        assert whole[places[5]:places[5] + 40] in commands.op_read_memory(vaults["A"], _TALK, offset=places[5])["body"]

    for command in ("find", "ask_memory", "search"):
        found = _same(_ask(vaults, audience, command, query="cormorant cites"), command)
        assert _TALK in _text(found)
        _tells_nothing(found, command, told)
    # A search cuts its passage where the words around the match end, which can be inside a reference.
    for start in places:
        cut = {"path": _TALK, "matched_part": 2, "excerpt": whole[start:start + 60],
               "passage": {"text": whole[start - 60:start], "part": 2, "offset": start - 60, "length": 60}}
        given = {}
        for variant, vault in vaults.items():
            with request_scope(_principal(audience)):
                given[variant] = egress.postfilter("find", {"results": [cut]}, vault)
        _tells_nothing(_same(given, start), whole[start - 60:start + 60], told)


_SHEET = f"{NOTES}/sheet.csv"
_SHEET_TEXT = "id,note\nr1,See [[Withheld/quiet-otter]] today\nr2,Notes/Withheld/quiet-otter.md today\nr3,A plain text\n"


def _guesses(letters: str) -> dict[str, tuple[str, dict[str, Any]]]:
    """Questions that a caller puts to a stored text with a part of a name that it guesses."""
    note = {"column": "note", "value": f"See [[Withheld/{letters}"}
    pointer, other = "page.frontmatter:/summary", "page.frontmatter:/related"
    return {
        "sheet-starts": ("query_data", {"path": _SHEET, "filters": [{**note, "op": "startswith"}]}),
        "sheet-contains": ("query_dataset", {"path": _SHEET, "filters": [{**note, "op": "contains"}], "aggregate": "count"}),
        "sheet-order": ("query_data", {"path": _SHEET, "filters": [{**note, "op": "gt"}]}),
        "page-contains": ("find", {"query": "probe", "filters": {pointer: {"$contains": f"see [[{letters}"}}}),
        "page-listing": ("find", {"query": "", "filters": {pointer: {"$contains": f"see [[{letters}"}}}),
        "page-not": ("find", {"query": "probe", "filters": {"$not": {pointer: {"$contains": f"see [[{letters}"}}}}),
        "page-equals": ("find", {"query": "probe", "filters": {other: {"$eq": f"[[{letters}tter]]"}}}),
        "page-bare": ("find", {"query": "probe", "filters": {pointer: {"$contains": letters}}}),
        "context-bare": ("find", {"query": "", "filters": {"unit.context": {"$contains": letters}}}),
        "context-whole": ("find", {"query": "", "filters": {"unit.context": {"$eq": f"for [[{letters}tter]]"}}}),
        "context-unit": ("find", {"query": "", "result_level": "unit", "filters": {
            "unit.category": {"$eq": "decision"}, "unit.context": {"$contains": letters}}}),
        "page-ask": ("ask_memory", {"query": "probe", "filters": {pointer: {"$contains": f"see [[{letters}"}}}),
    }


@pytest.mark.parametrize("audience", AUDIENCES)
def test_no_filter_confirms_a_letter_of_a_hidden_name(tmp_path: Path, audience: str) -> None:
    """A filter that ran on the stored text would give a hidden name back one letter at a time."""
    page = _page("Probe on [[quiet-otter]]", "A probe text.\n\n- [decision] Keep it closed (for [[quiet-otter]])", type="insight", summary='"see [[quiet-otter]] once"', related='"[[quiet-otter]]"')
    vaults = _twins(tmp_path, {**_filler(), PROBE: page, _SHEET: _SHEET_TEXT}, WITHHELD, audience)
    for (label, (command, right)), (_, wrong) in zip(_guesses("quiet-o").items(), _guesses("quiet-x").values(), strict=True):
        told = _same(_ask(vaults, audience, command, **right), label)
        guessed = _same(_ask(vaults, audience, command, **wrong), label)
        assert "__error__" not in told, (label, told)
        assert _hits(told) == _hits(guessed), label
        owner = [_hits(_call(vaults["A"], owner_principal(surface="mcp"), command, **question)) for question in (right, wrong)]
        assert owner[0] != owner[1], label
    marked = _call(vaults["A"], _principal(audience), "query_data", path=_SHEET, sort_by="note", filters=[
        {"column": "note", "op": "contains", "value": "[una"}])
    assert [row["id"] for row in marked["rows"]] == ["r1", "r2"]


@pytest.mark.parametrize("audience", AUDIENCES)
def test_no_filter_of_a_served_index_confirms_a_letter_of_a_hidden_name(
    tmp_path: Path, audience: str, warm_managed_cell: Any,
) -> None:
    """The served catalogue compares its columns with the stored text, so it may only propose pages, also under a `$not`."""
    page = _page("Probe", "A probe text.", type="insight", status='"see [[quiet-otter]] once"', domain='"[[quiet-otter]]"')
    vaults = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, audience)
    for vault in vaults.values():
        warm_managed_cell(vault)
    held = {}
    for letters in ("quiet-o", "quiet-x"):
        for label, condition in {
            "contains": {"page.status": {"$contains": letters}},
            "not-contains": {"$not": {"page.status": {"$contains": letters}}},
            "not-equal": {"page.domain": {"$ne": f"[[{letters}tter]]"}},
            "not-in": {"$not": {"page.domain": {"$in": [f"[[{letters}tter]]"]}}},
        }.items():
            told = _same(_ask(vaults, audience, "find", query="", filters=condition), label)
            assert "__error__" not in told, (label, told)
            held.setdefault(label, []).append(PROBE in _text(told))
    assert held == {"contains": [False] * 2, "not-contains": [True] * 2, "not-equal": [False] * 2, "not-in": [False] * 2}  # Every hidden link reads as one marker.
    marker = _same(_ask(vaults, audience, "find", query="", filters={"page.status": {"$contains": "[una"}}))
    assert PROBE in _text(marker)


@pytest.mark.parametrize("audience", AUDIENCES)
def test_no_near_title_confirms_a_letter_of_a_hidden_name(tmp_path: Path, audience: str) -> None:
    """A write to an unknown page is refused with the titles that contain or resemble what the caller sent."""
    pages = {PROBE: _page("Probe on [[quiet-otter]]", "A probe text."),
             "Knowledge Base/Notes/plain.md": _page("Probe of a quiet-owl", "A plain text.")}
    vault = _twins(tmp_path, {**_filler(), **pages}, WITHHELD, audience)["A"]

    def near(principal: Any, raw: str) -> list[str]:
        with request_scope(principal):
            return [title for title, _path in page_names.near_titles(vault, find.shared_resolver(vault), raw, budget_s=30)[0]]

    assert near(_principal(audience), "quiet-ot") == []
    assert near(_principal(audience), "Probe on [[quiet-ottex]]") == near(_principal(audience), "Probe on [[quiet-xxxex]]")
    assert near(_principal(audience), "quiet-ow") == ["Probe of a quiet-owl"]
    assert near(owner_principal(surface="mcp"), "quiet-ot") == ["Probe on [[quiet-otter]]"]


@pytest.mark.usefixtures("granted_writer")
@pytest.mark.parametrize("audience", AUDIENCES)
def test_no_edit_target_confirms_a_letter_of_a_hidden_name(tmp_path: Path, audience: str) -> None:
    """Text, a heading, a list item and a row name the place of an edit. A part of a hidden name names none."""
    body = ("Open quiet words, then [[quiet-otter]].\n\n## On [[quiet-otter]]\n\nText.\n\n"
            "- A claim about [[quiet-otter]] stands\n- Film [[quiet-otter]] [take: ]\n")
    vaults = _twins(tmp_path, {**_filler(), PROBE: _page("Probe", body, type="insight")}, WITHHELD, audience)
    ask = {"path": PROBE, "validate_only": True}
    places = {
        "text": ("edit", {"old_string": "[[quiet-{}", "new_string": "pin"}),
        "texts": ("edit", {"edits": [{"old_string": "[[quiet-{}", "new_string": "pin"}]}),
        "heading": ("edit", {"heading": "On [[quiet-{}tter]]", "new_string": "pin"}),
        "row": ("edit", {"row_key": "[[quiet-{}", "take": "pin"}),
        "claim": ("observe_memory", {"operation": "assess", "span": "[[quiet-{}", "verdict": "holding"}),
    }
    for label, (command, place) in places.items():
        told = [
            _same({variant: _call(vault, _writer(audience), command, **ask, **_spelled(place, letter),
                                  **({"why": "Edit the probe."} if command == "edit" else {}))
                   for variant, vault in vaults.items()}, label)
            for letter in "ox"
        ]
        assert _text(told[0]).replace("quiet-o", "quiet-x") == _text(told[1]), label
        assert "NOT_FOUND" in _text(told[0]) or "match_count\": 0" in _text(told[0]), (label, told[0])
    vault = vaults["A"]
    replaced = _call(vault, _writer(audience), "edit", path=PROBE, why="Edit the probe.", old_string="quiet", new_string="calm",
                     replace_all=True)
    taken = _call(vault, _writer(audience), "edit", **ask, why="Edit the probe.", row_key="film [una", take="fine")
    assert "__error__" not in replaced, replaced
    assert (taken["match_count"], taken["row"]) == (1, f"- Film {GONE} [take: fine]")
    stored = page_bytes(vault, PROBE).decode()
    assert "Open calm words" in stored and stored.count("[[quiet-otter]]") == 4


def _spelled(value: Any, letter: str) -> Any:
    if isinstance(value, dict):
        return {key: _spelled(item, letter) for key, item in value.items()}
    return [_spelled(item, letter) for item in value] if isinstance(value, list) else value.replace("{}", letter)


def _hits(answer: Any) -> Any:
    """How many rows or pages an answer gives, and which."""
    if "total_matched" in answer:
        return answer["total_matched"], answer["aggregate"]
    return sorted(set(re.findall(r"Knowledge Base/Notes/[\w-]+\.md", _text(answer))))


def _registered() -> list[str]:
    return sorted({command.name for command in (*commands.COMMANDS, *commands.PRODUCT_COMMANDS)})


@pytest.mark.parametrize("vault_backend", ["file"], indirect=True)  # The gate is one code path for both.
@pytest.mark.parametrize("audience", AUDIENCES)
def test_the_answer_and_the_error_of_every_command_pass_the_gate(tmp_path: Path, audience: str) -> None:
    """Every registered command, so that a new one cannot give out a text that no view judged."""
    # The pieces that name their page are taken from its text, as an excerpt is.
    page = "\n".join([_probe(), *(f"It cites {form}\n" for form in _forms())])
    vaults = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, audience)

    cuts = [_cuts(form)[0] for form in _forms() if not form.startswith(("[r]", "<"))]
    told = (*_TOLD, *_PIECES)
    wrong = []
    for name in _registered():
        answers, errors = {}, {}
        for variant, vault in vaults.items():
            with request_scope(_principal(audience)):
                try:
                    answers[variant] = egress.postfilter(
                        name, {"notes": [f"See:\n\n{form}" for form in _forms()], "rows": [{"text": form} for form in _forms()],
                               **_cut_answer(cuts)}, vault)
                except SourceCaptureError as error:  # A command that only the owner may call.
                    answers[variant] = type(error).__name__
                errors[variant] = str(egress.postfilter_error(name, OpError("INVALID", "\n".join(_forms())), vault))
        for kind, given in (("answer", answers), ("error", errors)):
            if not given["A"] == given["B"] == given["C"] or any(word in json.dumps(given["A"]) for word in told):
                wrong.append((name, kind, given["A"]))
    assert wrong == [], wrong[:3]


def test_the_owner_reads_every_reference_that_leads_to_no_hidden_page(tmp_path):
    """An entry that names no file, or names an open one in another spelling, is no hidden page. A list that is read
    without it is written back without it. A page that a rule withholds from the owner's session, or whose folder
    `_access.yaml` closes, is in no reply, so no list names it."""
    kept = [
        "Notes/lonely.md", "[[Notes/lonely]]", "[[Notes/lonely#part|Lonely]]", f"{NOTES}/lonely.md", "lonely.md",
        "Notes/never.md", "[[Notes/never]]", "docs/setup.md", "../setup.md", "https://example.org/a.md",
        "Elsewhere/quiet-otter.md", "see docs/setup.md now",
    ]
    hidden = [
        "Notes/Withheld/quiet-otter.md", "[[Notes/Withheld/quiet-otter]]", "[[Notes/Withheld/quiet-otter#part|Plan]]",
        f"{NOTES}/Withheld/quiet-otter.md", "Notes/Withheld/quiet-otter.md#part", r"Notes\Withheld\quiet-otter.md",
        "Notes/Withheld/quiet%2Dotter.md",
        # What the link rule opens, or a reader from the folder of the page.
        "Withheld/quiet-otter.md", "[[Withheld/quiet-otter]]", "./Withheld/quiet-otter.md", "../Notes/Withheld/quiet-otter.md",
        "see Notes/Withheld/quiet-otter.md now", "see Withheld/quiet-otter now", f"see {NOTES}/Withheld/quiet-otter.md now",
        f"see Notes/Withheld/{SPACED}.md now", f"/srv/vault/{NOTES}/Withheld/quiet-otter.md",
        "obsidian://open?vault=v&file=Notes%2FWithheld%2Fquiet-otter.md",
        f"evermatter://memory/{_ID}", f"see evermatter://memory/{_ID} now", "See Notes/Withheld/quiet-otter.md.",
        "**Withheld/quiet-otter**", f"see [[Withheld/{SPACED}]] now", f"[c](Withheld/{SPACED}.md)",
        "Withheld/quiet-otter.png",
    ]
    listed = [entry for pair in itertools.zip_longest(kept, hidden) for entry in pair if entry is not None]
    pages = {
        PROBE: _page("Probe", "Probe cites.", type="insight", title="Probe", sources=json.dumps(listed), transcripts=json.dumps(kept)),
        f"{NOTES}/one.md": _page("One", "One cites.", type="insight", title="One", superseded_by=json.dumps(kept[0])),
    }
    vault = _twins(tmp_path, {**_filler(), **pages}, WITHHELD, "owner")["A"]
    owner = owner_principal(surface="mcp")

    assert "__error__" in _call(vault, owner, "read_memory", path=f"{WITHHELD_DIR}/{NAME}.md")
    read = _call(vault, owner, "read_memory", path=PROBE)["frontmatter"]
    assert read["sources"] == kept
    assert read["transcripts"] == kept
    assert _call(vault, owner, "read_memory", path=f"{NOTES}/one.md")["frontmatter"]["superseded_by"] == kept[0]


@pytest.mark.parametrize("vault_backend", ["store"], indirect=True)
def test_the_owner_keeps_the_sources_whose_file_is_not_written_yet(tmp_path: Path) -> None:
    """Catches `sources` that leave the owner's read while the store holds the page and the disk does not yet."""
    kept = ["[[Notes/lonely]]", "Notes/lonely.md", f"{NOTES}/lonely.md"]
    page = _page("Probe", "Probe cites.", type="insight", title="Probe", sources=json.dumps(kept))
    vault = _twins(tmp_path, {**_filler(), PROBE: page}, WITHHELD, "owner")["A"]
    (vault / NOTES / "lonely.md").unlink()

    read = _call(vault, owner_principal(surface="mcp"), "read_memory", path=PROBE)
    assert read["frontmatter"]["sources"] == kept


def _sealed() -> dict[str, str]:
    """A policy that withholds each page with the tag `sealed`, wherever it is."""
    scope = "01ARZ3NDEKTSV4RRFFQ69G5FD0"
    return {
        "Knowledge Base/_Governance/scopes/sealed.yaml": f"governance_version: 1\nid: {scope}\nname: Sealed\ntags: [sealed]\n",
        "Knowledge Base/_Governance/rules/sealed.yaml":
            f'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FD1\nscope_ids: ["{scope}"]\naudience: external\nceiling: 0\n',
    }


@pytest.mark.parametrize("vault_backend", ["store"], indirect=True)
def test_a_page_that_cannot_be_judged_is_withheld_before_its_file_is_written(tmp_path: Path) -> None:
    """Catches a recalled statement that names a page with unproven classes, because the page's file is not written yet."""
    hidden = f"{NOTES}/ferry-draft.md"
    pages = {**_filler(), **_sealed(), PROBE: _page("Probe", "Probe cites.", type="insight", title="Probe")}
    unreadable = "---\ntitle: [\ntags: sealed\n---\n# Ferry Draft\n\nWithheld body text.\n"
    vault = _twins(tmp_path, pages, {hidden: unreadable}, "external")["A"]
    units = [
        {"ref": f"{hidden}#crew", "text": "The crew rests.", "provenance": {"path": hidden}},
        {"ref": f"{PROBE}#crew", "text": "The crew follows [[Notes/ferry-draft]].", "provenance": {"path": PROBE}},
    ]

    def verdicts() -> list[str]:
        _reset()
        with request_scope(_principal("external")):
            return egress.classify_units(vault, units)

    written = verdicts()
    (vault / hidden).unlink()
    assert verdicts() == written
    assert egress.UNIT_KEPT not in written


@pytest.mark.parametrize("vault_backend", ["store"], indirect=True)
def test_a_whole_page_is_judged_by_its_text_before_its_file_is_written(tmp_path: Path) -> None:
    """Catches a page that its own tag withholds and that reads as open, because the page's file is not written yet."""
    pages = {**_filler(), **_sealed(), PROBE: _page("Probe", "Probe cites.", type="insight", title="Probe")}
    hidden = f"{NOTES}/ferry-draft.md"
    vault = _twins(tmp_path, pages, {hidden: _page("Ferry Draft", "Withheld body text.", type="insight", tags=["sealed"])}, "external")["A"]

    def readable() -> dict[str, bool]:
        _reset()
        with request_scope(_principal("external")):
            test = egress.whole_page_test(vault)
            return {path: test(path) for path in (hidden, PROBE)}

    written = readable()
    assert written == {hidden: False, PROBE: True}
    for path in written:
        (vault / path).unlink()
    assert readable() == written


@pytest.mark.parametrize("audience", AUDIENCES)
def test_a_waiting_source_names_no_page_that_the_caller_cannot_see(tmp_path: Path, audience: str) -> None:
    """Catches the review of a Source that repeats, in the entry of a note made from it, the name of a withheld page."""
    source = "Knowledge Base/Sources/Articles/report.md"
    entries = [form.replace("{n}", NAME).replace("{s}", SPACED) for form in FORMS if form.startswith(("[[", "Knowledge Base/", "Notes/"))]
    page = _page("Report", "The full text of the report.", type="source", source_type="article", title="Report",
                 captured="2026-01-01", ingested_into=json.dumps([*entries, "[[Notes/lonely]]"]))
    vaults = _twins(tmp_path, {**_filler(), source: page}, WITHHELD, audience)
    asked: list[tuple[str, dict[str, Any]]] = [
        ("review_memory", {"mode": "attention", "limit": 100}),
        ("review_memory", {"mode": "upkeep"}), ("review_memory", {"mode": "attention", "sources": [source]}),
        ("propose_compilation", {"sources": [source]}),
    ]
    answers = {
        name: [re.sub(r'"first_surfaced_at": "[^"]*"', "", _text(_call(vault, _principal(audience), command, **arguments)))
               for command, arguments in asked]
        for name, vault in vaults.items()}
    assert any(source in answer for answer in answers["A"]), answers["A"]
    for (command, _arguments), withheld, absent in zip(asked, answers["A"], answers["B"], strict=True):
        assert not [told for told in _TOLD if told in withheld], (command, withheld)
        assert withheld == absent, command

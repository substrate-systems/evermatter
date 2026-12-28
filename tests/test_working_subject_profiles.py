"""A session is served the profiles of the subject it works on, whatever its turn says.

Each case runs the real recall path over a seeded vault: the project registry names a project's domain and
its repositories, the package derives the repository key from a clone's git config (the hook's tests pin the hook to
the same derivation), and the profiles block answers. The registry edit runs through the CLI and the service operation.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import pytest
import test_domain_profiles
from test_context_catalogue import _write
from test_domain_profiles import (
    BOTH_TURN,
    GAMES_TURN,
    GENERAL_TURN,
    KB,
    PROFILES,
    RULE,
    _activate,
    _cost,
    _refresh,
    _served,
    _set_budgets,
)
from test_governance_egress import _external
from test_working_set_withheld_twins import _withhold

from evermatter import __main__ as cli
from evermatter import (
    audit,
    commands,
    project_binding,
    project_keys,
    recall_summary,
    repository_identity,
    unit_corrections,
    vocabulary_topics,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.cli_ops import OpError
from evermatter.governance import principal
from evermatter.writer_lease import invoke_command

# The profile suite's vault, re-exported by assignment: a test that takes it is then no redefinition.
profiles_vault = test_domain_profiles.profiles_vault

REGISTRY = f"{KB}/_Schema/project-keys.yaml"
UNRELATED_TURN = "Fix the flaky test in the build"
ATLAS_SSH = "git@github.com:Acme/Atlas.git"
ATLAS_HTTPS = "https://github.com/acme/atlas"
BEACON = "github.com/acme/beacon"


@pytest.fixture(autouse=True)
def _roomy_replacement_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # These tests check what the block serves, not when: under parallel CI load the first activation's replacement
    # coverage overran its 0.1 s deadline (`budget_exhausted`) and the whole block came back "unavailable".
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)


def _registry(root: Path, body: str) -> None:
    _write(root, REGISTRY, "projects:\n" + body)
    _refresh(root)


def _clone(path: Path, url: str) -> Path:
    (path / ".git").mkdir(parents=True)
    (path / ".git" / "config").write_text(f'[remote "origin"]\n\turl = {url}\n', encoding="utf-8")
    return path


def _key(clone: Path) -> str:
    key = repository_identity.repository_key_for(str(clone))
    assert key
    return key


def _bind(root: Path, operation: str, who=None, **arguments) -> dict:
    """The service operation that binds a repository or a folder, called as the product command."""
    command = next(command for command in commands.PRODUCT_COMMANDS if command.name == "schema_memory")
    with principal.request_scope(who or principal.owner_principal(surface="library")):
        return invoke_command(command, root, operation=operation, **arguments)


ATLAS = "  atlas:\n    path: Projects/Atlas\n    domain: cooking\n    repositories:\n      - github.com/acme/atlas\n"


def test_a_bound_repositorys_unrelated_turn_gets_the_projects_profile_with_its_framing(profiles_vault, tmp_path) -> None:
    _registry(profiles_vault, ATLAS)
    clone = _clone(tmp_path / "clone", ATLAS_SSH)

    packet = _activate(profiles_vault, UNRELATED_TURN, repository=_key(clone))

    block = packet["domain_profiles"]
    assert block["state"] == "ready"
    assert _served(packet) == {"cooking": [RULE["cooking"]]}
    assert "standing goals" in block["about"]
    # Neither the key nor the remote comes back.
    assert _key(clone) not in json.dumps(packet) and "acme/atlas" not in json.dumps(packet).lower()


def test_the_hook_renders_the_services_framing_and_a_bare_label_when_an_older_service_sends_none(
    profiles_vault, tmp_path,
) -> None:
    """Defect: the hook held its own copy of the framing, so the two wordings drifted apart. The hook's header is the
    block's own `about`, and a block from a service that sends none renders under the bare label."""
    _registry(profiles_vault, ATLAS)
    block = _activate(profiles_vault, UNRELATED_TURN, repository=_key(_clone(tmp_path / "atlas", ATLAS_SSH)))["domain_profiles"]
    older = {key: value for key, value in block.items() if key != "about"}

    shown = hook._format_domain_profiles_block(block).splitlines()  # noqa: SLF001 - the hook's one renderer of the block
    bare = hook._format_domain_profiles_block(older).splitlines()  # noqa: SLF001

    assert shown[0] == f"- profiles: {block['about']}"
    assert bare[0] == "- profiles:" and bare[1:] == shown[1:] and len(shown) > 1


def test_the_same_turn_without_a_binding_gets_no_profile(profiles_vault, tmp_path) -> None:
    _registry(profiles_vault, ATLAS)
    other = _clone(tmp_path / "other", "git@github.com:acme/elsewhere.git")

    packet = _activate(profiles_vault, UNRELATED_TURN, repository=_key(other))

    assert packet["domain_profiles"]["state"] == "empty"
    assert packet["domain_profiles"]["profiles"] == []


def _topics(vault, repository: str) -> tuple[str, ...]:
    subjects = vocabulary_topics.working_subjects(vault, repository=repository, workspace="repo")
    return tuple(topic for subject in subjects for topic in subject.topics)


def test_the_working_subject_reads_the_registry_once_and_not_again_while_it_is_unchanged(
    profiles_vault, tmp_path, monkeypatch,
) -> None:
    """Defect: every hook recall carries a `workspace`, and a file-mode registry was parsed twice to find the
    subject's domains, at a cost that grows with the number of projects. An edit that keeps the file's size must
    still be seen."""
    _registry(profiles_vault, ATLAS.replace("cooking", "games"))
    key = _key(_clone(tmp_path / "atlas", ATLAS_SSH))
    parsed: list[str] = []
    real = project_keys.bounded_yaml.safe_load
    monkeypatch.setattr(
        project_keys.bounded_yaml, "safe_load",
        lambda text, *a, **k: (parsed.append(text) if str(text).startswith("projects:") else None, real(text, *a, **k))[1],
    )

    first = _topics(profiles_vault, key)
    again = _topics(profiles_vault, key)

    assert len(parsed) == 1
    assert first == again == ("games",)

    _write(profiles_vault, REGISTRY, "projects:\n" + ATLAS.replace("cooking", "music"))
    edited = _topics(profiles_vault, key)

    assert len(parsed) == 2
    assert edited == ("music",)


def test_the_session_start_turn_is_ready_with_the_projects_profile(profiles_vault, tmp_path) -> None:
    _registry(profiles_vault, ATLAS)
    clone = _clone(tmp_path / "clone", ATLAS_HTTPS)

    packet = _activate(profiles_vault, "", repository=_key(clone))

    assert packet["domain_profiles"]["state"] == "ready"
    assert list(_served(packet)) == ["cooking"]


def test_a_clone_over_another_remote_spelling_and_a_hand_written_listing_still_match(profiles_vault, tmp_path) -> None:
    """The registry's listing is written by hand in any spelling; the clone's origin is whatever git recorded."""
    _registry(profiles_vault, ATLAS.replace("github.com/acme/atlas", "https://user@GitHub.com/Acme/Atlas.git"))

    over_ssh = _activate(profiles_vault, UNRELATED_TURN, repository=_key(_clone(tmp_path / "a", ATLAS_SSH)))
    over_https = _activate(profiles_vault, UNRELATED_TURN, repository=_key(_clone(tmp_path / "b", ATLAS_HTTPS)))

    assert list(_served(over_ssh)) == list(_served(over_https)) == ["cooking"]


def test_a_named_workspace_serves_its_registered_project_whatever_its_case(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS)

    packet = _activate(profiles_vault, UNRELATED_TURN, workspace="ATLAS")
    unregistered = _activate(profiles_vault, UNRELATED_TURN, workspace="atlas-fork")

    assert list(_served(packet)) == ["cooking"]
    assert unregistered["domain_profiles"]["state"] == "empty"


def test_subject_domains_keep_their_own_slot_beside_the_domains_the_turn_selects(profiles_vault, tmp_path) -> None:
    _registry(profiles_vault, ATLAS)
    _set_budgets(profiles_vault, profile_domains_max=2)
    clone = _clone(tmp_path / "clone", ATLAS_SSH)

    served = _served(_activate(profiles_vault, BOTH_TURN, repository=_key(clone)))

    assert {"cooking", "games", "music"} <= set(served)
    # The turn's own domains come first; the subject's follows them.
    assert list(served).index("cooking") > max(list(served).index("games"), list(served).index("music"))


def test_a_budget_for_one_profile_serves_the_turns_domain_and_not_the_bound_subjects(profiles_vault) -> None:
    """The subject's domain never displaces what the turn named: with room for one profile, the turn's is the one served."""
    _registry(profiles_vault, ATLAS)
    roomy = _activate(profiles_vault, GAMES_TURN, workspace="atlas")
    assert {"games", "cooking"} <= set(_served(roomy))
    _set_budgets(profiles_vault, profiles_max_chars=_cost(roomy, "games"))

    tight = _activate(profiles_vault, GAMES_TURN, workspace="atlas")

    assert list(_served(tight)) == ["games"]
    assert "cooking" in [entry["domain"] for entry in tight["domain_profiles"]["omitted"]]


def test_a_cap_of_zero_turns_subject_domains_off(profiles_vault, tmp_path) -> None:
    _registry(profiles_vault, ATLAS)
    _set_budgets(profiles_vault, profile_subject_domains_max=0)
    clone = _clone(tmp_path / "clone", ATLAS_SSH)

    packet = _activate(profiles_vault, UNRELATED_TURN, repository=_key(clone))

    assert packet["domain_profiles"]["state"] == "empty"


def test_a_subject_domain_that_is_also_selected_takes_only_the_subjects_slot(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS.replace("cooking", "games"))
    _set_budgets(profiles_vault, profile_domains_max=1, profile_subject_domains_max=1)

    served = _served(_activate(profiles_vault, BOTH_TURN, workspace="atlas"))

    # The one selected slot is left for music, because games already holds the subject's.
    assert {"games", "music"} <= set(served)


def test_a_domain_that_several_routes_reach_names_the_turn_first_then_the_subject_then_the_ancestor(profiles_vault) -> None:
    """Defect: a domain reached by the turn and by the working subject was labelled by whichever route the block
    compiled last, so the agent could not tell that the turn itself had asked for it."""
    games_turn = _activate(profiles_vault, GAMES_TURN, workspace="atlas")  # no project yet: games by the turn, media as ancestor
    _registry(profiles_vault, ATLAS.replace("cooking", "media"))
    media_subject = _activate(profiles_vault, GAMES_TURN, workspace="atlas")
    _registry(profiles_vault, ATLAS.replace("cooking", "games"))
    games_subject = _activate(profiles_vault, GAMES_TURN, workspace="atlas")

    def routes(packet: dict) -> dict[str, str]:
        return {entry["domain"]: entry["basis"]["route"] for entry in packet["domain_profiles"]["profiles"]}

    assert routes(games_turn) == {"games": "lexical", "media": "ancestor"}
    # Media is the subject's domain and also the parent of the turn's: the subject route outranks the ancestor route.
    assert routes(media_subject) == {"games": "lexical", "media": "subject"}
    # Games is the subject's domain and also the turn's: the turn's reading outranks the subject route.
    assert routes(games_subject) == {"games": "lexical", "media": "ancestor"}
    assert _subjects_by_domain(games_subject)["games"] == [{"label": "Atlas", "how": "workspace"}]


def test_a_caller_who_cannot_see_the_projects_profile_gets_nothing_that_shows_it_exists(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS)
    _withhold(profiles_vault, f"{PROFILES}/cooking.md", ceiling=0)
    _refresh(profiles_vault)

    with_project = _activate(profiles_vault, UNRELATED_TURN, workspace="atlas", who=_external())
    without = _activate(profiles_vault, UNRELATED_TURN, who=_external())

    assert with_project["domain_profiles"] == without["domain_profiles"]
    assert "cooking" not in json.dumps(with_project["domain_profiles"])


def test_a_caller_who_cannot_read_the_registry_is_served_no_project(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS)
    _withhold(profiles_vault, REGISTRY, ceiling=0)
    _refresh(profiles_vault)

    packet = _activate(profiles_vault, UNRELATED_TURN, workspace="atlas", who=_external())

    assert packet["domain_profiles"]["state"] == "empty"


def test_the_empty_and_the_held_block_carry_no_framing(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS)
    first = _activate(profiles_vault, UNRELATED_TURN, workspace="atlas")

    held = _activate(profiles_vault, UNRELATED_TURN, workspace="atlas", continuity=first["continuity"])
    empty = _activate(profiles_vault, GENERAL_TURN)

    assert "about" in first["domain_profiles"]
    assert [entry["state"] for entry in held["domain_profiles"]["profiles"]] == ["unchanged"]
    assert "about" not in held["domain_profiles"] and "about" not in empty["domain_profiles"]


def test_a_bind_refuses_a_remote_that_another_project_lists_and_changes_nothing(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS + f"  beacon:\n    path: Projects/Beacon\n    repositories: [{BEACON}]\n")
    before = (profiles_vault / REGISTRY).read_bytes()

    with pytest.raises(project_binding.ProjectBindingError) as refused:
        project_binding.plan_bind(profiles_vault, "atlas", BEACON)

    assert refused.value.code == "REPOSITORY_LISTED_ELSEWHERE"
    assert "beacon" in refused.value.message and "evermatter project unbind" in refused.value.message
    assert (profiles_vault / REGISTRY).read_bytes() == before


def test_a_bind_beside_a_block_scalar_that_cannot_be_spliced_is_refused_and_changes_nothing(profiles_vault) -> None:
    """Defect: an entry that ends in a block scalar and is followed by a top-level key made the splice fail to
    parse, and the parse error escaped the bind as a traceback instead of the entry-shape refusal."""
    _registry(profiles_vault, ATLAS + "  beacon:\n    path: Projects/Beacon\n    notes: |\n      Kept by hand.\nowner: me\n")
    before = (profiles_vault / REGISTRY).read_bytes()

    with pytest.raises(project_binding.ProjectBindingError) as refused:
        project_binding.plan_bind(profiles_vault, "beacon", BEACON)

    assert refused.value.code == "PROJECT_ENTRY_SHAPE"
    assert (profiles_vault / REGISTRY).read_bytes() == before


def test_a_hand_edited_double_listing_loads_matches_neither_and_reports_a_finding(
    profiles_vault, tmp_path, caplog
) -> None:
    both = f"      - {BEACON}\n"
    _registry(
        profiles_vault,
        ATLAS.replace("      - github.com/acme/atlas\n", f"      - github.com/acme/atlas\n{both}")
        + f"  beacon:\n    path: Projects/Beacon\n    domain: games\n    repositories: [{BEACON}]\n",
    )
    clone = _clone(tmp_path / "clone", "git@github.com:acme/beacon.git")

    with caplog.at_level(logging.WARNING, logger=project_keys.log.name):
        registry = project_keys.load_project_registry(profiles_vault)
    doubled = _activate(profiles_vault, UNRELATED_TURN, repository=_key(clone))
    other = _activate(profiles_vault, UNRELATED_TURN, repository=_key(_clone(tmp_path / "atlas", ATLAS_SSH)))

    assert registry.domains_for("atlas") == ("cooking",) and registry.domains_for("beacon") == ("games",)
    assert any(BEACON in finding for finding in registry.binding_findings())
    assert BEACON in caplog.text
    assert doubled["domain_profiles"]["state"] == "empty"
    # The remote that only one project lists still binds.
    assert list(_served(other)) == ["cooking"]


def test_binding_in_one_clone_serves_every_clone_and_unbinding_restores_the_registry(
    profiles_vault, tmp_path, monkeypatch, capsys
) -> None:
    """The CLI route: bind in one clone, and a recall from another clone of the same remote is served the profile."""
    original = (
        "# Projects the owner works on.\n"
        "  atlas:\n    path: Projects/Atlas  # the main repository\n    domain: cooking\n"
        "  beacon:\n    path: Projects/Beacon\n"
    )
    _registry(profiles_vault, original)
    registry_before = (profiles_vault / REGISTRY).read_text(encoding="utf-8")
    first = _clone(tmp_path / "first", ATLAS_SSH)
    second = _clone(tmp_path / "second", ATLAS_HTTPS)

    monkeypatch.chdir(first)
    bound = cli._dispatch_main(["project", "bind", "atlas", "--vault", str(profiles_vault)])
    _refresh(profiles_vault)
    served = _activate(profiles_vault, UNRELATED_TURN, repository=_key(second))
    bound_text = (profiles_vault / REGISTRY).read_text(encoding="utf-8")
    unbound = cli._dispatch_main(["project", "unbind", "--vault", str(profiles_vault)])
    _refresh(profiles_vault)
    after = _activate(profiles_vault, UNRELATED_TURN, repository=_key(second))

    assert (bound, unbound) == (0, 0)
    assert list(_served(served)) == ["cooking"]
    assert "github.com/acme/atlas" in bound_text and "# the main repository" in bound_text
    assert after["domain_profiles"]["state"] == "empty"
    assert (profiles_vault / REGISTRY).read_text(encoding="utf-8") == registry_before
    assert "Error" not in capsys.readouterr().err


def test_binding_a_folder_outside_git_serves_that_folder_and_unbinding_restores_the_registry(
    profiles_vault, tmp_path, monkeypatch, capsys
) -> None:
    """Outside a repository the CLI lists the working folder's key; a session in that folder is served the project."""
    _registry(profiles_vault, ATLAS.replace("    repositories:\n      - github.com/acme/atlas\n", ""))
    registry_before = (profiles_vault / REGISTRY).read_text(encoding="utf-8")
    loose = tmp_path / "loose"
    loose.mkdir()
    monkeypatch.chdir(loose)

    bound = cli._dispatch_main(["project", "bind", "atlas", "--vault", str(profiles_vault)])
    out = capsys.readouterr().out
    _refresh(profiles_vault)
    key = repository_identity.workspace_key(str(loose))
    served = _activate(profiles_vault, UNRELATED_TURN, workspace=key)
    listed = (profiles_vault / REGISTRY).read_text(encoding="utf-8")
    unbound = cli._dispatch_main(["project", "unbind", "--vault", str(profiles_vault)])
    _refresh(profiles_vault)
    after = _activate(profiles_vault, UNRELATED_TURN, workspace=key)

    assert (bound, unbound) == (0, 0)
    root = repository_identity.workspace_root(str(loose))
    assert "workspaces:" in listed and key in listed and root not in listed and root in out
    assert list(_served(served)) == ["cooking"]
    assert after["domain_profiles"]["state"] == "empty"
    assert (profiles_vault / REGISTRY).read_text(encoding="utf-8") == registry_before


def test_the_vault_the_command_binds_in_comes_from_the_vault_path_setting(
    profiles_vault, tmp_path, monkeypatch, capsys
) -> None:
    """With no `--vault`, `project bind` finds the vault by `EVERMATTER_VAULT_PATH`, the name that the rest of the CLI reads."""
    _registry(profiles_vault, ATLAS.replace("    repositories:\n      - github.com/acme/atlas\n", ""))
    loose = tmp_path / "loose"
    loose.mkdir()
    monkeypatch.chdir(loose)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(profiles_vault))

    bound = cli._dispatch_main(["project", "bind", "atlas"])

    assert bound == 0
    assert "VAULT_NOT_FOUND" not in capsys.readouterr().err
    assert "workspaces:" in (profiles_vault / REGISTRY).read_text(encoding="utf-8")


NO_REPOSITORY = ATLAS.replace("    repositories:\n      - github.com/acme/atlas\n", "")


def test_the_service_binds_a_remote_by_url_previews_without_writing_and_unbinds(profiles_vault, tmp_path) -> None:
    """An agent that cannot compute a key names the remote; the service lists it, and any clone is then served."""
    _registry(profiles_vault, NO_REPOSITORY)
    before = (profiles_vault / REGISTRY).read_bytes()

    preview = _bind(profiles_vault, "preview-binding", project="atlas", target=ATLAS_SSH)
    unchanged = (profiles_vault / REGISTRY).read_bytes()
    bound = _bind(profiles_vault, "bind-project", project="atlas", target=ATLAS_SSH)
    _refresh(profiles_vault)
    served = _activate(profiles_vault, UNRELATED_TURN, repository=_key(_clone(tmp_path / "clone", ATLAS_HTTPS)))
    again = _bind(profiles_vault, "bind-project", project="atlas", target=ATLAS_HTTPS)
    removed = _bind(profiles_vault, "unbind-project", target=ATLAS_HTTPS)

    assert unchanged == before and (preview["changed"], preview["applied"]) == (True, False)
    assert bound["user_summary"].startswith("Bound the repository github.com/acme/atlas to project atlas.")
    assert bound["applied"] and "No profile is served" not in bound["user_summary"]
    assert list(_served(served)) == ["cooking"]
    assert (again["changed"], again["applied"]) == (False, False)
    assert removed["projects"] == ["atlas"] and (profiles_vault / REGISTRY).read_bytes() == before


def test_a_bind_to_a_project_without_a_domain_says_that_no_profile_will_be_served(profiles_vault) -> None:
    """Defect: the bind reported success for a project that names no domain, so nothing was ever served for it and
    nothing said why."""
    _registry(profiles_vault, NO_REPOSITORY.replace("    domain: cooking\n", ""))

    bound = _bind(profiles_vault, "bind-project", project="atlas", target=ATLAS_SSH)

    assert bound["applied"]
    assert "Bound the repository github.com/acme/atlas to project atlas." in bound["user_summary"]
    assert "No profile is served for it until project atlas has a domain" in bound["user_summary"]
    assert "domain: <domain key>" in bound["user_summary"]


def test_the_service_binds_a_folder_by_its_path_and_a_session_there_is_served(profiles_vault, tmp_path) -> None:
    _registry(profiles_vault, NO_REPOSITORY)
    folder = tmp_path / "notes"
    folder.mkdir()
    key = repository_identity.workspace_key(str(folder))

    bound = _bind(profiles_vault, "bind-project", project="atlas", target=str(folder))
    _refresh(profiles_vault)
    served = _activate(profiles_vault, UNRELATED_TURN, workspace=key)
    elsewhere = _activate(profiles_vault, UNRELATED_TURN, workspace=repository_identity.workspace_key(str(tmp_path)))

    assert bound["target"]["kind"] == "folder" and key in (profiles_vault / REGISTRY).read_text(encoding="utf-8")
    assert list(_served(served)) == ["cooking"]
    assert elsewhere["domain_profiles"]["state"] == "empty"


def test_an_agent_without_hooks_that_sends_its_folder_path_is_served_the_bound_project(profiles_vault, tmp_path) -> None:
    # A hookless agent cannot compute a key; it sends the folder it works in (seen in a real Claude Code run).
    _registry(profiles_vault, NO_REPOSITORY)
    folder = tmp_path / "notes"
    folder.mkdir()
    _bind(profiles_vault, "bind-project", project="atlas", target=str(folder))
    _refresh(profiles_vault)

    served = _activate(profiles_vault, UNRELATED_TURN, workspace=str(folder))
    elsewhere = _activate(profiles_vault, UNRELATED_TURN, workspace=str(tmp_path))

    assert list(_served(served)) == ["cooking"]
    assert elsewhere["domain_profiles"]["state"] == "empty"


@pytest.mark.parametrize("share", ["//host/share/atlas", "\\\\host\\share\\atlas", "/\\host\\share\\atlas"])
def test_a_recall_never_probes_a_network_share(share, monkeypatch) -> None:
    """Probing a share would make a Windows service connect out to the named host with its own credentials."""
    from evermatter import project_binding

    probed: list[str] = []
    monkeypatch.setattr(project_binding.os.path, "isdir", lambda path: probed.append(path) or True)

    assert project_binding.recall_folder(share) is not None
    assert probed == []


@pytest.mark.parametrize(("bound", "sent"), [
    ("/srv/elsewhere/atlas", "/srv/elsewhere/atlas/"),
    ("C:\\example\\atlas", "C:\\example\\atlas"),
])
def test_a_folder_path_the_service_cannot_see_recalls_as_it_was_bound(profiles_vault, bound, sent) -> None:
    # Bindings and recalls share one path normalisation, so a client's path matches without the service seeing it.
    _registry(profiles_vault, NO_REPOSITORY)
    _bind(profiles_vault, "bind-project", project="atlas", target=bound)
    _refresh(profiles_vault)

    assert list(_served(_activate(profiles_vault, UNRELATED_TURN, workspace=sent))) == ["cooking"]


def test_the_service_refuses_a_target_that_is_neither_a_remote_nor_an_absolute_folder(profiles_vault) -> None:
    _registry(profiles_vault, NO_REPOSITORY)
    before = (profiles_vault / REGISTRY).read_bytes()

    with pytest.raises(OpError, match="TARGET_UNRECOGNISED"):
        _bind(profiles_vault, "bind-project", project="atlas", target="relative/folder")

    assert (profiles_vault / REGISTRY).read_bytes() == before


def test_a_relative_path_with_a_dotted_first_segment_is_no_remote(profiles_vault) -> None:
    """Defect: `notes.d/atlas` has the shape of the bare `host/path` spelling, so the bind listed a relative path as
    if it were a remote."""
    _registry(profiles_vault, NO_REPOSITORY)
    before = (profiles_vault / REGISTRY).read_bytes()

    with pytest.raises(OpError, match="TARGET_UNRECOGNISED") as refused:
        _bind(profiles_vault, "bind-project", project="atlas", target="notes.d/atlas")

    assert "remote URL" in str(refused.value) and "absolute path" in str(refused.value)
    assert (profiles_vault / REGISTRY).read_bytes() == before
    assert project_binding.parse_target("github.com/acme/atlas").value == "github.com/acme/atlas"


def test_a_caller_who_cannot_see_the_whole_vault_cannot_bind_or_preview(profiles_vault) -> None:
    _registry(profiles_vault, NO_REPOSITORY)
    _withhold(profiles_vault, f"{PROFILES}/cooking.md", ceiling=0)
    before = (profiles_vault / REGISTRY).read_bytes()

    bound = _bind(profiles_vault, "bind-project", who=_external(), project="atlas", target=ATLAS_SSH)
    previewed = _bind(profiles_vault, "preview-binding", who=_external(), project="atlas", target=ATLAS_SSH)

    assert bound["available"] is False and previewed["available"] is False
    assert (profiles_vault / REGISTRY).read_bytes() == before


def test_a_remote_url_serves_the_project_as_its_key_does(profiles_vault) -> None:
    """An agent cannot compute the key, so `repository` also takes the remote URL itself."""
    _registry(profiles_vault, ATLAS)

    over_url = _activate(profiles_vault, UNRELATED_TURN, repository=ATLAS_SSH)
    over_key = _activate(
        profiles_vault, UNRELATED_TURN, repository=repository_identity.repository_key("github.com/acme/atlas"),
    )
    other = _activate(profiles_vault, UNRELATED_TURN, repository="git@github.com:acme/elsewhere.git")

    assert list(_served(over_url)) == list(_served(over_key)) == ["cooking"]
    assert other["domain_profiles"]["state"] == "empty"


def test_a_folder_key_listed_on_two_projects_loads_matches_neither_and_the_audit_names_it(profiles_vault, tmp_path) -> None:
    folder = tmp_path / "shared"
    folder.mkdir()
    key = repository_identity.workspace_key(str(folder))
    _registry(
        profiles_vault,
        NO_REPOSITORY.replace("    domain: cooking\n", f"    domain: cooking\n    workspaces: [{key}]\n")
        + f"  beacon:\n    path: Projects/Beacon\n    domain: games\n    workspaces: [{key}]\n",
    )

    doubled = _activate(profiles_vault, UNRELATED_TURN, workspace=key)
    report = audit.audit(profiles_vault, categories=["project_binding"])

    assert doubled["domain_profiles"]["state"] == "empty"
    [finding] = report.findings
    assert (finding.category, finding.path) == ("project_binding", project_keys.registry_relpath())
    assert key in finding.detail and "atlas" in finding.detail and "beacon" in finding.detail
    assert "unbind-project" in finding.proposed_fix or "unbind_project" in finding.proposed_fix


# --------------------------------------------------------------------------- #
# Each served profile names the project it came from
# --------------------------------------------------------------------------- #


def _subjects_by_domain(packet: dict) -> dict[str, list[dict[str, str]] | None]:
    """Each served or omitted entry's `subjects`, or None for an entry that names no project."""
    block = packet["domain_profiles"]
    return {entry["domain"]: entry.get("subjects") for entry in (*block["profiles"], *block["omitted"])}


def test_a_profile_from_the_requests_repository_names_the_project_and_how_it_was_found(profiles_vault, tmp_path) -> None:
    _registry(profiles_vault, ATLAS)
    clone = _clone(tmp_path / "atlas", ATLAS_SSH)

    packet = _activate(profiles_vault, UNRELATED_TURN, repository=_key(clone))

    assert _subjects_by_domain(packet) == {"cooking": [{"label": "Atlas", "how": "repository"}]}
    assert "subjects" not in packet["domain_profiles"]


def test_a_profile_from_the_requests_workspace_key_names_the_project(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS)

    packet = _activate(profiles_vault, UNRELATED_TURN, workspace="atlas")

    assert _subjects_by_domain(packet) == {"cooking": [{"label": "Atlas", "how": "workspace"}]}


def test_a_profile_from_a_listed_folder_key_names_the_project(profiles_vault, tmp_path) -> None:
    folder = tmp_path / "work"
    folder.mkdir()
    key = repository_identity.workspace_key(str(folder))
    _registry(profiles_vault, NO_REPOSITORY.replace("    domain: cooking\n", f"    domain: cooking\n    workspaces: [{key}]\n"))

    packet = _activate(profiles_vault, UNRELATED_TURN, workspace=key)

    assert _subjects_by_domain(packet) == {"cooking": [{"label": "Atlas", "how": "folder"}]}


def test_only_the_profile_the_project_brought_names_it(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS)

    packet = _activate(profiles_vault, GAMES_TURN, workspace="atlas")

    # `games` came from the turn and `media` is its ancestor: neither came from Atlas.
    assert _subjects_by_domain(packet) == {"games": None, "media": None, "cooking": [{"label": "Atlas", "how": "workspace"}]}
    assert "subjects" not in {key for entry in packet["domain_profiles"]["profiles"] if entry["domain"] == "games" for key in entry}


def test_a_cap_of_zero_names_no_project(profiles_vault) -> None:
    _registry(profiles_vault, ATLAS)
    _set_budgets(profiles_vault, profile_subject_domains_max=0)

    # The turn picks cooking itself, so a capped-out subject must not claim the entry the turn brought.
    packet = _activate(profiles_vault, "Which slow braises suit tonight", workspace="atlas")

    assert _subjects_by_domain(packet)["cooking"] is None
    assert set(_subjects_by_domain(packet).values()) == {None}


def test_a_known_subjects_goals_survive_a_selection_that_could_not_run_and_the_reply_says_the_turn_was_not_read(
    profiles_vault, monkeypatch,
) -> None:
    from test_domain_profiles import _keyword_lexstore, _keyword_reading_down

    from evermatter import domain_profile_selection

    _registry(profiles_vault, ATLAS)
    monkeypatch.setattr(domain_profile_selection, "lexstore", _keyword_lexstore(_keyword_reading_down))

    first = _activate(profiles_vault, GAMES_TURN, workspace="atlas")
    held = _activate(profiles_vault, GAMES_TURN, workspace="atlas", continuity=first["continuity"])
    empty_turn = _activate(profiles_vault, "", workspace="atlas")

    block = first["domain_profiles"]
    assert block["state"] == "ready" and block["selection"] == "none"
    assert [entry["domain"] for entry in block["profiles"]] == ["cooking"]
    assert _subjects_by_domain(first) == {"cooking": [{"label": "Atlas", "how": "workspace"}]}
    # A held generation comes back unchanged and is dropped from the compact block, yet the gap stays visible.
    assert [(entry["domain"], entry["state"]) for entry in held["domain_profiles"]["profiles"]] == [("cooking", "unchanged")]
    for packet in (first, held):
        compact = recall_summary.project(packet)
        assert recall_summary._LIMIT_PROFILES_UNREAD in compact["limits"]
    assert [entry["subjects"] for entry in recall_summary.project(first)["domain_profiles"]["profiles"]] == [
        [{"label": "Atlas", "how": "workspace"}]
    ]
    # An empty turn selects nothing by design: that is no gap.
    assert recall_summary._LIMIT_PROFILES_UNREAD not in recall_summary.project(empty_turn).get("limits", [])


@pytest.mark.parametrize("workspace", [None, "atlas"], ids=["no project", "a project with no profile page"])
def test_a_vault_without_profile_pages_answers_a_turn_with_no_goals_not_a_failure(profiles_vault, workspace) -> None:
    _registry(profiles_vault, ATLAS)
    for page in (profiles_vault / PROFILES).glob("*.md"):
        page.unlink()
    _refresh(profiles_vault)

    packet = _activate(profiles_vault, GAMES_TURN, workspace=workspace)

    assert packet["domain_profiles"]["state"] == "empty"
    assert not any("topic profiles" in limit for limit in packet.get("limits") or ())



# Every repository the task touches serves its project
# --------------------------------------------------------------------------- #

HARBOR = "  harbor:\n    path: Projects/Harbor\n    domain: media\n    repositories:\n      - github.com/acme/harbor\n"
HARBOR_SSH = "git@github.com:Acme/Harbor.git"


def _two_projects(vault, tmp_path) -> tuple[str, str]:
    """Registers Atlas (cooking) and Harbor (media); returns the keys of a clone of each."""
    _registry(vault, ATLAS + HARBOR)
    return _key(_clone(tmp_path / "atlas", ATLAS_SSH)), _key(_clone(tmp_path / "harbor", HARBOR_SSH))


def test_every_repository_the_task_touches_serves_its_project_in_the_order_named(profiles_vault, tmp_path) -> None:
    """Defect: a session that moved from one project's repository into another's was served only the first's goals."""
    atlas, harbor = _two_projects(profiles_vault, tmp_path)

    harbor_first = _activate(profiles_vault, UNRELATED_TURN, repositories=[HARBOR_SSH, atlas])
    atlas_first = _activate(profiles_vault, UNRELATED_TURN, repositories=[atlas, harbor])
    beside_one = _activate(profiles_vault, UNRELATED_TURN, repository=atlas, repositories=[harbor])

    assert list(_served(harbor_first)) == ["media", "cooking"]
    assert list(_served(atlas_first)) == ["cooking", "media"]
    # `repository` is the working folder's own: it follows the repositories the task touched.
    assert list(_served(beside_one)) == ["media", "cooking"]
    assert _subjects_by_domain(harbor_first) == {
        "media": [{"label": "Harbor", "how": "repository"}],
        "cooking": [{"label": "Atlas", "how": "repository"}],
    }
    # Neither a key nor a remote comes back.
    shown = json.dumps(harbor_first).lower()
    assert atlas not in shown and harbor not in shown and "acme/" not in shown


def test_the_subject_cap_lists_the_project_it_cut_and_a_single_repository_lists_it_too(profiles_vault, tmp_path) -> None:
    """Defect: the cap dropped a working subject's goals silently, so the agent never learned they existed."""
    atlas, harbor = _two_projects(profiles_vault, tmp_path)
    _set_budgets(profiles_vault, profile_subject_domains_max=1)

    touched = _activate(profiles_vault, UNRELATED_TURN, repositories=[harbor, atlas])
    folder_and_workspace = _activate(profiles_vault, UNRELATED_TURN, repository=harbor, workspace="atlas")

    for packet in (touched, folder_and_workspace):
        block = packet["domain_profiles"]
        assert list(_served(packet)) == ["media"]
        assert block["omitted"] == [{
            "domain": "cooking", "label": "Cooking", "ref": f"{PROFILES}/cooking.md", "basis": {"route": "subject"},
            "subjects": [{"label": "Atlas", "how": "repository" if packet is touched else "workspace"}],
        }]
    assert touched["domain_profiles"]["state"] == "ready"
    # The compact reply every MCP client gets by default names the cut profile too.
    assert recall_summary.project(touched)["domain_profiles"]["omitted"] == touched["domain_profiles"]["omitted"]


def test_a_subject_the_cap_cut_that_is_served_as_an_ancestor_says_ancestor(profiles_vault, tmp_path) -> None:
    """Defect: a subject domain that the subject cap cut but the turn's domain brought in as its parent said it came
    from the subject, a route that did not serve it."""
    atlas, harbor = _two_projects(profiles_vault, tmp_path)
    _set_budgets(profiles_vault, profile_subject_domains_max=1)

    block = _activate(profiles_vault, GAMES_TURN, repositories=[atlas, harbor])["domain_profiles"]

    media = next(entry for entry in block["profiles"] if entry["domain"] == "media")
    assert media["basis"] == {"route": "ancestor", "of": "games"} and "subjects" not in media


def test_a_subject_the_cap_cut_leaves_no_trace_for_a_caller_who_cannot_see_its_profile(profiles_vault, tmp_path) -> None:
    atlas, harbor = _two_projects(profiles_vault, tmp_path)
    _set_budgets(profiles_vault, profile_subject_domains_max=1)
    _withhold(profiles_vault, f"{PROFILES}/cooking.md", ceiling=0)
    _refresh(profiles_vault)

    with_cut = _activate(profiles_vault, UNRELATED_TURN, repositories=[harbor, atlas], who=_external())
    without = _activate(profiles_vault, UNRELATED_TURN, repositories=[harbor], who=_external())

    assert with_cut["domain_profiles"] == without["domain_profiles"]
    assert "cooking" not in json.dumps(with_cut["domain_profiles"])


@pytest.mark.parametrize(
    "repositories",
    [["github.com/acme/r1", "github.com/acme/r2", "github.com/acme/r3", "github.com/acme/r4", "github.com/acme/r5"], ["x" * 513]],
    ids=["five repositories", "one over-long entry"],
)
def test_repositories_beyond_the_limits_are_refused_by_name_before_any_read(
    profiles_vault, monkeypatch, repositories,
) -> None:
    """Defect: an unbounded list made one request cost a registry read per entry, and a refusal that named no limit
    left the caller guessing what to change."""

    def read_registry(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the registry was read before the list was refused")

    monkeypatch.setattr(vocabulary_topics, "working_subjects", read_registry)

    with pytest.raises(ValueError, match=r"^INVALID_REPOSITORIES: .*at most 4 strings of at most 512 characters"):
        _activate(profiles_vault, UNRELATED_TURN, repositories=repositories)


def test_the_cli_and_rest_doors_pass_the_list_and_refuse_a_fifth_repository_by_name(
    profiles_vault, tmp_path, monkeypatch, capsys,
) -> None:
    """Defect: a door that dropped the list, or coerced a repeated flag or a JSON array into something else, served
    the task's first repository alone without saying so."""
    from starlette.testclient import TestClient

    from evermatter import server

    _two_projects(profiles_vault, tmp_path)
    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(profiles_vault))
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "sekret")
    monkeypatch.setattr(server, "load_dotenv", lambda *a, **k: None)
    five = [f"github.com/acme/r{number}" for number in range(5)]

    code = cli._dispatch_main(["activate", UNRELATED_TURN, "--repositories", HARBOR_SSH, "--repositories", ATLAS_SSH, "--json"])
    served = json.loads(capsys.readouterr().out)["data"]
    refused_code = cli._dispatch_main(["activate", UNRELATED_TURN, *(a for remote in five for a in ("--repositories", remote)), "--json"])
    refused = json.loads(capsys.readouterr().out)

    client = TestClient(server.build_server(require_auth=False).http_app())
    headers = {"Authorization": "Bearer sekret"}
    rest = client.post("/api/activate_context", json={"turn": UNRELATED_TURN, "repositories": [ATLAS_SSH, HARBOR_SSH]}, headers=headers)
    rest_refused = client.post("/api/activate_context", json={"turn": UNRELATED_TURN, "repositories": five}, headers=headers)

    assert code == 0 and list(_served(served)) == ["media", "cooking"]
    assert list(_served(rest.json()["data"])) == ["cooking", "media"]
    assert refused_code != 0 and refused["error"]["code"] == "INVALID_REPOSITORIES" and "at most 4" in refused["error"]["message"]
    assert rest_refused.status_code == 400 and rest_refused.json()["error"]["code"] == "INVALID_REPOSITORIES"


@pytest.mark.parametrize(
    ("turn", "repository", "subject_cap", "served", "state"),
    [
        ("", ATLAS_SSH, 2, ["cooking"], "ready"),
        (GAMES_TURN, ATLAS_SSH, 2, ["cooking"], "ready"),
        ("", ATLAS_SSH, 0, [], "empty"),
        (GAMES_TURN, ATLAS_SSH, 0, [], "unavailable"),
        ("", "git@github.com:Acme/Unlisted.git", 2, [], "empty"),
        (GAMES_TURN, "git@github.com:Acme/Unlisted.git", 2, [], "unavailable"),
    ],
)
def test_a_spent_budget_serves_the_named_repositorys_goals_and_says_what_went_unread(
    profiles_vault, tmp_path, monkeypatch, turn, repository, subject_cap, served, state,
) -> None:
    """Defect: a caller that names its repository got `unavailable` and no goal line once the request budget was
    spent, because a spent budget skipped the whole stage. Reading an unread turn as `empty` instead would claim it
    touched no profile. A block is `unavailable` only when the turn's own profiles went unread and nothing else is served."""
    from evermatter import request_budget, working_set

    _two_projects(profiles_vault, tmp_path)
    _set_budgets(profiles_vault, profile_subject_domains_max=subject_cap)
    real = working_set.budget_exhausted
    # The real check with a reserve no budget holds, so the request records the skip as it does on a slow host.
    monkeypatch.setattr(
        working_set, "budget_exhausted",
        lambda stage, **kwargs: real(stage, **({"reserve": 1e9} if stage == "working_set.profiles" else kwargs)),
    )

    budget = request_budget.RequestBudget(seconds=600)
    token = request_budget.set_current(budget)
    try:
        packet = _activate(profiles_vault, turn, repository=repository)
    finally:
        request_budget.reset_current(token)

    assert list(_served(packet)) == served
    assert packet["domain_profiles"]["state"] == state
    assert packet["domain_profiles"]["selection"] == "none"
    # Only a turn whose profiles went unread tells the agent that topic profiles were cut.
    skipped = (budget.as_ledger_block() or {}).get("skipped") or ()
    assert ("working_set.profiles" in skipped) is bool(turn)


@pytest.mark.parametrize(("turn", "focus", "order"), [
    ("", None, ["profiles", "listing"]),
    # A focus reaches task pages, so the positions behind it must not wait for the profiles.
    ("", "The flaky test", ["listing", "profiles"]),
    (UNRELATED_TURN, None, ["listing", "profiles"]),
])
def test_the_start_of_a_session_reads_its_profiles_before_the_listing(
    profiles_vault, monkeypatch, turn, focus, order,
) -> None:
    """A hook's first recall has no words, so nothing in it depends on the turn, and the listing can cost far more."""
    from evermatter import domain_profiles, skills_context

    ran: list[str] = []
    read, listing = domain_profiles.read, skills_context.compile_listing
    monkeypatch.setattr(domain_profiles, "read", lambda *args, **kwargs: (ran.append("profiles"), read(*args, **kwargs))[1])
    monkeypatch.setattr(
        skills_context, "compile_listing", lambda *args, **kwargs: (ran.append("listing"), listing(*args, **kwargs))[1],
    )
    _registry(profiles_vault, ATLAS)

    packet = _activate(profiles_vault, turn, workspace="ATLAS", conversation={"focus": focus} if focus else None)

    assert ran == order
    assert list(_served(packet)) == ["cooking"] and packet["skills"]["state"] in ("ready", "empty")


def test_a_listing_that_uses_all_the_time_leaves_the_profiles_whole(profiles_vault, monkeypatch) -> None:
    from evermatter import request_budget, skills_context

    _registry(profiles_vault, ATLAS)
    whole = _activate(profiles_vault, "", workspace="ATLAS")
    listing = skills_context.compile_listing

    def slow(*args, **kwargs):
        built = listing(*args, **kwargs)
        # Too little for any later stage, and enough for the terminal filter.
        budget.deadline = time.monotonic() + 0.9
        return built

    monkeypatch.setattr(skills_context, "compile_listing", slow)
    with request_budget.bound_to(50) as budget:
        packet = _activate(profiles_vault, "", workspace="ATLAS")

    assert budget.skipped, "the listing used the time of the stages after it"
    assert packet["domain_profiles"] == whole["domain_profiles"] and list(_served(packet)) == ["cooking"]

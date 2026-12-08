"""Vault resolution and service start read the layout once per vault and refuse a vault that cannot say it."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from evermatter import layout, product_invoke, server_runtime
from evermatter import vault as vault_module
from evermatter.__main__ import main
from evermatter.governance import projection_runtime

KB = "Knowledge Base"
RECORD = f"_Schema/{layout.RECORD_NAME}"
WRAPPER_RECORD = f"{KB}/_Schema/{layout.RECORD_NAME}"


def _write(vault: Path, rel: str, text: str = "") -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _lay_out_schema_at_the_vault_root(vault: Path) -> None:
    """Move the schema folder out of the wrapper and keep the shipped sentinel reachable, so the folder stays a vault."""
    shutil.move(vault / KB / "_Schema", vault / "_Schema")
    _write(vault, ".exomem/schema/SKILL.md", "---\nname: exomem\n---\n")


def _start_runtime():
    return server_runtime.initialize_runtime(load_dotenv_func=lambda **_kwargs: None)


def _stub_the_background_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_runtime, "_start_metrics_persistence", lambda: None)
    monkeypatch.setattr(server_runtime, "_start_retrieval_runtime", lambda _root, **_kwargs: None)
    monkeypatch.setattr(server_runtime, "_start_derived_drain", lambda _root: None)
    projection_runtime._clear_preactivated_runtimes_for_tests()


class _Spy:
    """Counts how often the layout is read from disk."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.reads = 0
        real = layout.inspect

        def counted(vault_root: Path):
            self.reads += 1
            return real(vault_root)

        monkeypatch.setattr(layout, "inspect", counted)


def test_the_accessor_reads_the_layout_once_and_again_only_after_the_record_changes(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A read per call would walk the disk on every operation; a stale answer would hide a relayout."""
    _write(vault, WRAPPER_RECORD, "layout: nested\n")
    spy = _Spy(monkeypatch)

    assert layout.of(vault) is layout.Layout.NESTED
    assert layout.of(vault) is layout.Layout.NESTED
    assert spy.reads == 1

    _write(vault, WRAPPER_RECORD, "layout: root\nunmanaged: [Archive]\n")

    assert layout.of(vault) is layout.Layout.ROOT
    assert layout.of(vault) is layout.Layout.ROOT
    assert spy.reads == 2


def test_the_accessor_sees_a_schema_folder_that_appears_after_the_first_answer(vault: Path) -> None:
    """The first answer was `nested`. A vault-root schema folder with no record must refuse now, not at a restart."""
    assert layout.of(vault) is layout.Layout.NESTED

    _lay_out_schema_at_the_vault_root(vault)

    with pytest.raises(layout.LayoutError) as refused:
        layout.of(vault)
    assert refused.value.code == "LAYOUT_RECORD_MISSING"


def test_the_accessor_does_not_keep_a_refusal_after_the_record_is_written(vault: Path) -> None:
    """The remedy is to write the record. The next call must then answer, not repeat the refusal."""
    _lay_out_schema_at_the_vault_root(vault)
    with pytest.raises(layout.LayoutError):
        layout.of(vault)

    _write(vault, RECORD, "layout: root\n")

    assert layout.of(vault) is layout.Layout.ROOT


def test_service_start_refuses_a_vault_root_schema_folder_with_no_record_and_names_the_remedy(
    vault: Path,
) -> None:
    _lay_out_schema_at_the_vault_root(vault)

    with pytest.raises(layout.LayoutError) as refused:
        _start_runtime()

    assert refused.value.code == "LAYOUT_RECORD_MISSING"
    assert RECORD in refused.value.remediation
    assert "layout: root" in refused.value.remediation


def test_an_explicit_vault_root_is_refused_the_same_way(vault: Path) -> None:
    """`resolve_vault_for` checks a root that a caller hands it without going through the environment."""
    _lay_out_schema_at_the_vault_root(vault)

    with pytest.raises(layout.LayoutError) as refused:
        product_invoke.resolve_vault_for("get_page", {}, vault)

    assert refused.value.code == "LAYOUT_RECORD_MISSING"


def test_a_record_with_a_leftover_second_schema_folder_still_starts_and_status_reports_the_leftover(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A crashed relayout leaves both folders. Refusing here would leave the vault unable to start and to repair."""
    _write(vault, WRAPPER_RECORD, "layout: nested\n")
    _write(vault, "_Schema/SKILL.md")
    _stub_the_background_workers(monkeypatch)

    runtime = _start_runtime()

    assert runtime.vault_root == vault
    assert main(["status", "--vault", str(vault), "--json"]) == 0
    reported = json.loads(capsys.readouterr().out)["layout"]
    assert reported["layout"] == "nested"
    assert reported["leftover_schema_folders"] == ["_Schema"]


def test_a_stray_vault_root_schema_folder_beside_a_nested_vault_with_no_record_still_starts(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """No record and two schema folders is a stray folder beside a `nested` vault: refusing would stop a vault that has pages."""
    _write(vault, "_Schema/SKILL.md")
    _stub_the_background_workers(monkeypatch)

    runtime = _start_runtime()

    assert runtime.vault_root == vault
    assert layout.of(vault) is layout.Layout.NESTED
    assert main(["status", "--vault", str(vault), "--json"]) == 0
    reported = json.loads(capsys.readouterr().out)["layout"]
    assert reported["layout"] == "nested" and reported["record"] is None
    assert reported["leftover_schema_folders"] == ["_Schema"]
    assert RECORD in reported["remedy"] and "stray folder" in reported["remedy"]


def test_serve_prints_the_refusal_code_and_the_remedy(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """`str(error)` carries the code and the message only: without the remedy the operator reads a dead end."""
    from evermatter import server

    _lay_out_schema_at_the_vault_root(vault)
    monkeypatch.setattr(server, "run", lambda **_kwargs: vault_module.resolve_vault())

    assert main(["--transport", "stdio"]) == 1

    shown = capsys.readouterr().err
    assert "LAYOUT_RECORD_MISSING" in shown
    assert RECORD in shown


def test_a_command_that_takes_a_root_vault_by_flag_reads_it_as_root(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    """A command that reads its vault path without `resolve_vault` read a root vault's managed root as `Knowledge Base/`.

    `personalize` refused a fresh root vault as "not initialised", and `doctor` reported its index, log and
    project key registry as missing, both with `--vault` and with only `EVERMATTER_VAULT_PATH`.
    """
    from evermatter import init

    vault = tmp_path / "flat"
    init.init_vault(vault, initialize_state=False, vault_layout="root")
    for spelling, env in (
        (["--vault", str(vault)], None),
        ([f"--vault={vault}"], None),
        ([], str(vault)),
    ):
        if env is None:
            monkeypatch.delenv("EVERMATTER_VAULT_PATH", raising=False)
        else:
            monkeypatch.setenv("EVERMATTER_VAULT_PATH", env)
        layout.bind(tmp_path)  # a process that has served something else: the command must move it
        assert main(["personalize", *spelling, "--dry-run", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["vault"] == str(vault)

        main(["doctor", *spelling, "--json"])
        checks = {check["id"]: check for check in json.loads(capsys.readouterr().out)["checks"]}
        for check_id in ("vault.index", "vault.log", "vault.project_keys"):
            assert checks[check_id]["status"] == "pass", checks[check_id]


def _an_invalid_record(vault: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    _write(vault, RECORD, "layout: root\nunmanaged: Reference\n")
    return RECORD


def _a_busy_store(vault: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    from evermatter.collection_store import connection

    def busy(_vault_root: Path):
        raise connection.busy("the store is busy")

    monkeypatch.setattr(layout, "bind", busy)
    return "Retry shortly"


def _a_damaged_manifest(vault: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    from evermatter import state_migration

    def damaged(vault_root: Path):
        raise state_migration.StateMigrationManifestError(vault_root / state_migration.MANIFEST_NAME, "not JSON")

    monkeypatch.setattr(layout, "bind", damaged)
    return "the state migration manifest is unreadable or invalid"


# The record names a fix; a busy store is a normal, passing state, so its refusal names a retry and no repair; a
# damaged manifest keeps its own reason, which no retry fixes.
_FAILED_BINDS = {
    "an invalid record": _an_invalid_record,
    "a busy store": _a_busy_store,
    "a damaged manifest": _a_damaged_manifest,
}


@pytest.mark.parametrize("fail", _FAILED_BINDS.values(), ids=_FAILED_BINDS.keys())
def test_a_page_command_refuses_a_root_vault_whose_layout_it_cannot_read(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch, fail
) -> None:
    """The binding of `--vault` swallows a failed read, so `backfill-media` read a root vault as `nested` and
    reported "no Knowledge Base/ directory; nothing to back-fill" as a success."""
    from evermatter import init, kbdir

    vault = tmp_path / "flat"
    init.init_vault(vault, initialize_state=False, vault_layout="root")
    kbdir.unbind()
    named = fail(vault, monkeypatch)

    assert main(["backfill-media", "--vault", str(vault), "--dry-run"]) == 1

    heard = capsys.readouterr()
    assert named in heard.err
    assert "nothing to back-fill" not in heard.out + heard.err


def test_a_subcommand_that_reads_pages_without_the_fence_refuses_a_root_vault_whose_layout_it_cannot_read(
    tmp_path: Path, capsys
) -> None:
    """`backup run` calls no `require`, so after the binding of `--vault` failed it read a root vault as `nested`,
    and its sampled restore checked none of the vault's notes."""
    from evermatter import init, kbdir

    vault = tmp_path / "flat"
    init.init_vault(vault, initialize_state=False, vault_layout="root")
    kbdir.unbind()
    _write(vault, RECORD, "layout: root\nunmanaged: Reference\n")

    assert main(["backup", "run", "--vault", str(vault)]) == 1

    assert RECORD in capsys.readouterr().err
